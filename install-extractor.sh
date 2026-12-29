#!/usr/bin/env bash
# Dedicated interpreter for the resident public Instagram worker.
set -euo pipefail
cd "$(dirname "$0")"
dest=${1:-.runtime/instagram-worker}
python=${PYTHON:-python3}
if [[ ! -x "$dest/bin/python" ]]; then
    "$python" -m venv "$dest"
fi
"$dest/bin/python" -I -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "The extractor requires Python 3.11 or newer")'
"$dest/bin/python" -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: -r requirements-worker.txt
"$dest/bin/python" -m pip check
MEDIAHUB_WARM_SESSION=0 "$dest/bin/python" -I src/public_worker.py --ignore-config --no-plugin-dirs --no-cookies -- </dev/null >/dev/null
"$dest/bin/python" -I -c 'import curl_cffi, yt_dlp.version; print("yt-dlp", yt_dlp.version.__version__, "curl-cffi", curl_cffi.__version__)'
touch "$dest/.ready"
printf 'INSTAGRAM_PUBLIC_PYTHON=%s/bin/python\n' "$(cd "$dest" && pwd)"
