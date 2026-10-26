#!/bin/bash

# Parse this function before pulling: Git may replace deploy.sh while it runs.
# Always exec the selected commit's script before installing or restarting.
main() {
    set -euo pipefail
    cd "${MEDIAHUB_DEPLOY_DIR:-/home/zubayr/mediahub}" || {
        echo "FATAL: project directory not found"; exit 1;
    }
    if ! git diff --quiet || ! git diff --cached --quiet; then
        echo "FATAL: tracked local edits exist. Resolve them before deployment."
        exit 1
    fi

    local revision
    if [[ "${1:-}" == "--prepared" ]]; then
        revision="${2:-}"
    else
        if ! git fetch origin main; then
            echo "FATAL: could not fetch origin/main"; exit 1
        fi
        revision="${1:-$(git rev-parse origin/main)}"
        if [[ ! "$revision" =~ ^[0-9a-f]{40}$ ]] ||
           ! git merge-base --is-ancestor "$revision" origin/main; then
            echo "FATAL: requested revision must be a commit on origin/main"; exit 1
        fi
        if ! git merge-base --is-ancestor HEAD "$revision"; then
            echo "FATAL: server checkout is ahead of or diverged from the requested revision. No files were reset."
            exit 1
        fi
        if ! git merge --ff-only "$revision"; then
            echo "FATAL: could not fast-forward to the requested revision"; exit 1
        fi
        exec bash ./deploy.sh --prepared "$revision"
    fi
    if [[ ! "$revision" =~ ^[0-9a-f]{40}$ ]] || [[ "$(git rev-parse HEAD)" != "$revision" ]]; then
        echo "FATAL: checkout does not match the requested deployment revision"; exit 1
    fi
    echo "Deploying webhook revision: $revision"

    # Empty optional GitHub Secrets must not hide .env.deploy values.
    local setting
    for setting in ALWAYSDATA_API_TOKEN ALWAYSDATA_ACCOUNT ALWAYSDATA_SITE_ID ALWAYSDATA_SERVICE_ID; do
        if [[ -z "${!setting:-}" ]]; then unset "$setting"; fi
    done
    if [[ ! -d .venv ]]; then python3 -m venv .venv || exit 1; fi
    if ! .venv/bin/python -m pip install -q --pre --no-cache-dir --no-compile -r requirements.txt; then
        echo "FATAL: dependency installation failed"; exit 1
    fi
    if ! .venv/bin/python -m app.check_runtime; then
        echo "FATAL: webhook configuration failed; see DEPLOY_ALWAYSDATA.md"; exit 1
    fi
    if ! .venv/bin/python -m app.restart_service --check; then
        echo "FATAL: restart credentials are missing/invalid. Configure .env.deploy or ALWAYSDATA_* GitHub Secrets for the webhook Site or Service."
        exit 1
    fi
    # grep -q could close the pipe early and fail a healthy producer via SIGPIPE.
    if ! .venv/bin/python -m yt_dlp --list-impersonate-targets 2>&1 | grep -E 'curl_cffi[[:space:]]*$' >/dev/null; then
        echo "FATAL: Instagram browser impersonation support is missing"; exit 1
    fi

    # Publish the marker atomically, and never restart after a failed write.
    local marker
    marker=$(mktemp app/.build_revision.XXXXXX) || exit 1
    if ! printf '%s\n' "$revision" > "$marker" || ! mv -fT -- "$marker" app/build_revision.txt; then
        rm -f -- "$marker"
        echo "FATAL: could not write the build revision; Service was not restarted."
        exit 1
    fi
    if ! .venv/bin/python -m app.restart_service; then exit 1; fi

    local attempt
    for attempt in 1 2 3 4 5 6; do
        sleep 5
        if .venv/bin/python -m app.check_webhook --expected-revision "$revision"; then
            echo "Deploy complete: webhook + streaming healthy at $revision"
            return
        fi
    done
    echo "FATAL: new webhook service did not become healthy. Inspect the AlwaysData Service and Site."
    exit 1
}

main "$@"
