#!/usr/bin/env bash
# Assemble a separate release. Never change a running site in this step.
set -euo pipefail
umask 077
sha=$1 previous=$2 run=$3
[[ $sha =~ ^[a-f0-9]{40}$ && $previous =~ ^[a-f0-9]{40}$ && $run =~ ^[0-9]+-[0-9]+$ ]]
root=/home/zubayr/mediahub
cd "$root"
test "$PWD" = "$HOME/mediahub"
test "$(pwd -P)" = "$root"
test -d .runtime && test ! -L .runtime
old="$root/.runtime/rust-$previous"
stage="$root/.runtime/.stage-$run"
dest="$root/.runtime/rust-$sha"
test -f .env && test -f "$old/start" && test ! -L "$old/start"
test -d "$stage" && test ! -L "$stage"
test "$("$old/start" revision)" = "$previous"
echo 'Old launcher verified.'
(cd "$stage" && sha256sum -c mediahub.sha256)
chmod 700 "$stage/mediahub"
test "$("$stage/mediahub" revision)" = "$sha"
for tool in yt-dlp ffmpeg ffprobe; do
    src=$(readlink -e -- "$old/$tool")
    test -x "$src"
    ln -s "$src" "$stage/$tool"
done
test -x .venv/bin/python
.venv/bin/python -I - "$old" "$stage" "$previous" <<'PY'
from pathlib import Path
import sys, re, curl_cffi, yt_dlp.version
assert yt_dlp.version.__version__=="2026.08.19"
old,stage=map(Path,sys.argv[1:3])
source=(old/"start").read_text()
assert "dirname" in source and sys.argv[3] not in source
assert source.count('exec "$here/mediahub"')==1
flags="""export INSTAGRAM_PUBLIC_PYTHON=/home/zubayr/mediahub/.venv/bin/python
export INSTAGRAM_PUBLIC_WORKERS=1 INSTAGRAM_PREWARM_SESSION=true
export INSTAGRAM_STREAM_FIRST=true USE_RAM_TEMP=true
export TELEGRAM_PROGRESS_DELAY_MS=900 TELEGRAM_BOT_API_BASE=https://api.telegram.org
"""
(stage/"start").write_text(source.replace('exec "$here/mediahub"',flags+'exec "$here/mediahub"'))
PY
chmod 700 "$stage/start"
bash -n "$stage/start"
test "$("$stage/start" revision)" = "$sha"
echo 'Checking dependencies and required resident worker.'
if ! timeout 70 "$stage/start" check >/dev/null 2>&1; then
    echo 'New release check failed before activation.'
    exit 1
fi
echo 'New release check passed, one resident extractor, Cloud Bot API.'
echo 'Verifying the live database and Telegram webhook with the previous release.'
if ! timeout 30 "$old/start" verify >/dev/null 2>&1; then
    echo 'Previous release failed to verify its own webhook.'
    exit 1
fi
if [[ -e "$dest" || -L "$dest" ]]; then
    test -d "$dest" && test ! -L "$dest"
    for f in mediahub mediahub.sha256 start; do
        cmp -s "$stage/$f" "$dest/$f"
    done
    for f in ffmpeg ffprobe yt-dlp; do
        test "$(readlink -e "$dest/$f")" = "$(readlink -e "$stage/$f")"
    done
    rm -- "$stage/mediahub" "$stage/mediahub.sha256" "$stage/start" "$stage/ffmpeg" "$stage/ffprobe" "$stage/yt-dlp"
    rmdir -- "$stage"
else
    mv -T -- "$stage" "$dest"
fi
test "$("$dest/start" revision)" = "$sha"
echo 'Ready to switch. The active command and production database were not changed.'
# Optional external public source check. Keep URLs and upstream details out of logs.
.venv/bin/python -I - "$dest" <<'PY'
from pathlib import Path
import json, re, subprocess, sys
url="https://www.instagram.com/reel/Dd1GcxHMJyQ/"
try:
    p=subprocess.run([str(Path(sys.argv[1])/"start"),"probe-cold",url,url],capture_output=True,text=True,timeout=100)
    lines=re.sub(r"\x1b\[[0-9;]*m","",p.stdout+p.stderr).splitlines()
    slots=[]
    for line in lines:
        if line.startswith("{"):
            d=json.loads(line)
            if "resolve_ms" in d:
                v=d["items"][0]
                assert v["kind"]=="video" and v["dimensions"]==[720,1280]
                slots.append(int(d["resolve_ms"]))
        if "lookup_ms=" in line:
            print("Worker times",[(k,int(v)) for k,v in re.findall(r"\b(startup_ms|init_ms|lookup_ms|queue_ms)=(\d+)",line)])
    if p.returncode==0 and len(slots)==2:
        print("Verified public MP4 720x1280, uncached resolve_ms",slots)
    else:
        print("No complete pair of public probes, no Telegram message sent.")
except Exception:
    print("Public probe inconclusive, no Telegram message sent.")
PY
