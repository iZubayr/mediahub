#!/usr/bin/env bash
# Dedicated interpreter for the resident public Instagram worker.
set -euo pipefail
cd "$(dirname "$0")"
dest=${1:-.runtime/instagram-worker}
python=${PYTHON:-python3}
if [[ ! -x "$dest/bin/python" ]]; then
    "$python" -m venv "$dest"
fi
"$dest/bin/python" -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: -r requirements-worker.txt
"$dest/bin/python" -I -c 'import curl_cffi, yt_dlp.version; assert yt_dlp.version.__version__ == "2026.08.19"'
touch "$dest/.ready"
printf 'INSTAGRAM_PUBLIC_PYTHON=%s/bin/python\n' "$(cd "$dest" && pwd)"
