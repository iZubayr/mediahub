#!/bin/bash
set -uo pipefail

# Run on the SSH host. AlwaysData Services run elsewhere; do not use pkill.
cd /home/zubayr/mediahub || { echo "FATAL: project directory not found"; exit 1; }

if ! git diff --quiet || ! git diff --cached --quiet; then
    echo "FATAL: tracked local edits exist. Resolve them before deployment."
    exit 1
fi
if ! git fetch origin main || ! git merge --ff-only origin/main; then
    echo "FATAL: could not fast-forward to origin/main"
    exit 1
fi
revision=$(git rev-parse HEAD) || exit 1

if [ ! -d .venv ]; then
    python3 -m venv .venv || exit 1
fi
if ! .venv/bin/python -m pip install -q --pre -r requirements.txt; then
    echo "FATAL: dependency installation failed"
    exit 1
fi
if ! .venv/bin/python -m app.check_runtime; then
    echo "FATAL: webhook configuration failed; see DEPLOY_ALWAYSDATA.md"
    exit 1
fi
if ! .venv/bin/python -m app.restart_service --check; then
    exit 1
fi
if ! .venv/bin/python -m yt_dlp --list-impersonate-targets 2>&1 | grep -Eq 'curl_cffi[[:space:]]*$'; then
    echo "FATAL: Instagram browser impersonation support is missing"
    exit 1
fi
# Read once at app startup so health can distinguish an old live process.
printf '%s\n' "$revision" > app/build_revision.txt
if ! .venv/bin/python -m app.restart_service; then
    exit 1
fi

# Warmup can take time on a small host. Failure must fail deployment.
for attempt in 1 2 3 4 5 6; do
    sleep 5
    if .venv/bin/python -m app.check_webhook --expected-revision "$revision"; then
        echo "Deploy complete: webhook + streaming healthy at $revision"
        exit 0
    fi
done
echo "FATAL: new webhook service did not become healthy. Inspect the AlwaysData Service and Site."
exit 1
