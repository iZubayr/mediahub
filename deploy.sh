#!/usr/bin/env bash
set -euo pipefail
cd "${MEDIAHUB_DEPLOY_DIR:-/home/zubayr/mediahub}"
revision=${1:?Expected a commit SHA and a prebuilt binary in .runtime/}
[[ "$revision" =~ ^[0-9a-f]{40}$ ]]
git diff --quiet HEAD
git merge-base --is-ancestor HEAD "$revision"
git merge-base --is-ancestor "$revision" origin/main
binary=".runtime/mediahub-$revision"
test -f "$binary"
chmod 755 "$binary"
"$binary" check-deploy
git merge --ff-only "$revision"
test "$(git rev-parse HEAD)" = "$revision"
mkdir -p bin
if [[ ! -x bin/yt-dlp ]]; then bash install-yt-dlp.sh bin; fi
"$binary" check
if [[ -x bin/mediahub ]]; then cp -p bin/mediahub bin/mediahub.previous; fi
mv -fT "$binary" bin/mediahub
bin/mediahub restart
for attempt in 1 2 3 4 5 6; do
    sleep 5
    if bin/mediahub verify; then
        echo "MediaHub $revision is healthy"
        exit 0
    fi
done
echo "Webhook health check failed. Inspect the site log and previous binary." >&2
exit 1
