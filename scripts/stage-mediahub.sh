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
# This release changes the embedded adapter, not the dependency set.
# Reuse the checked environment without updating or reinstalling any package.
worker="$root/.runtime/extractor-$previous"
test -x .venv/bin/python
test -d "$worker" && test ! -L "$worker"
test -f "$worker/.owner" && test ! -L "$worker/.owner"
test "$(cat "$worker/.owner")" = "$previous"
test -f "$worker/.ready"
test -f "$stage/requirements-worker.txt"
test -f "$stage/src/public_worker.py"
test -f "$stage/tests/worker_offline.py"
cmp -s "$old/requirements-worker.txt" "$stage/requirements-worker.txt"
test "$(readlink -e "$old/yt-dlp")" = "$(readlink -e "$worker/bin/yt-dlp")"
echo 'Reusing the verified anonymous extractor runtime.'
test -x "$worker/bin/python" && test -x "$worker/bin/yt-dlp"
export PYTHONDONTWRITEBYTECODE=1
"$worker/bin/python" -I -B -c 'import curl_cffi, yt_dlp.version; assert (yt_dlp.version.__version__, curl_cffi.__version__)==("2026.12.12","0.17.0")'
test "$("$worker/bin/yt-dlp" --ignore-config --no-plugin-dirs --version)" = 2026.12.12
timeout 65 "$worker/bin/python" -I -B "$stage/tests/worker_offline.py"
ln -s "$worker/bin/yt-dlp" "$stage/yt-dlp"
for tool in ffmpeg ffprobe; do
    src=$(readlink -e -- "$old/$tool")
    test -x "$src"
    ln -s "$src" "$stage/$tool"
done
.venv/bin/python -I - "$old" "$stage" "$previous" "$worker" <<'PY'
from pathlib import Path
import sys
old,stage=map(Path,sys.argv[1:3])
source=(old/"start").read_text()
assert "dirname" in source and ("rust-" + sys.argv[3]) not in source
assert source.count('exec "$here/mediahub"')==1
flags=f"""export INSTAGRAM_PUBLIC_PYTHON={sys.argv[4]}/bin/python
export INSTAGRAM_PUBLIC_WORKERS=1 INSTAGRAM_PREWARM_SESSION=true
export INSTAGRAM_STREAM_FIRST=true USE_RAM_TEMP=true
export TELEGRAM_PROGRESS_DELAY_MS=900 TELEGRAM_BOT_API_BASE=https://api.telegram.org
"""
assert source.count(flags)==1
limits = ("export WEBHOOK_UPDATE_WORKERS=8 MUSIC_CONCURRENCY=5 MUSIC_FULL_CONCURRENCY=5 "
          "AUDIO_CONCURRENCY=5 AUDIO_RAM_MAX_MB=192\n")
assert source.count(limits) == 1
worker=Path(sys.argv[4])
assert worker.resolve()==worker and (worker/"bin/python").is_file()
directive = 'export YT_DLP_BINARY="$here/yt-dlp"'
print("YT_DLP_BINARY path occurrences", source.count(directive), "standalone exports", source.splitlines().count(directive))
# Older launchers can also set FFmpeg on the same export line. Pin the
# effective setting immediately before the unique exec, leave other flags intact.
entry = 'exec "$here/mediahub"'
assert source.count(directive + "\n" + entry) == 1
source = ''.join(line for line in source.splitlines(keepends=True) if line.rstrip() != directive)
source = source.replace(entry, directive + '\n' + entry)
assert source.splitlines().count(directive) == 1 and source.count(directive + "\n" + entry) == 1
(stage/"start").write_text(source)
PY
chmod 700 "$stage/start"
bash -n "$stage/start"
test "$("$stage/start" revision)" = "$sha"
echo 'Checking dependencies and required resident worker.'
if ! timeout 70 "$stage/start" check >"$stage/start-check.log" 2>&1; then
    echo 'New release check failed before activation.'
    exit 1
fi
grep -qx '2026.12.12' "$stage/start-check.log"
rm -- "$stage/start-check.log" "$stage/install-extractor.sh" "$stage/src/public_worker.py" "$stage/tests/worker_offline.py"
rmdir -- "$stage/src" "$stage/tests"
echo 'New release check passed, one resident extractor, Cloud Bot API.'
echo 'Confirmed yt-dlp 2026.12.12, curl-cffi 0.17.0 and Rust startup.'
echo 'Verifying the live database and Telegram webhook with the previous release.'
if ! timeout 30 "$old/start" verify >/dev/null 2>&1; then
    echo 'Previous release failed to verify its own webhook.'
    exit 1
fi
if [[ -e "$dest" || -L "$dest" ]]; then
    test -d "$dest" && test ! -L "$dest"
    for f in mediahub mediahub.sha256 start requirements-worker.txt; do
        cmp -s "$stage/$f" "$dest/$f"
    done
    for f in ffmpeg ffprobe yt-dlp; do
        test "$(readlink -e "$dest/$f")" = "$(readlink -e "$stage/$f")"
    done
    rm -- "$stage/requirements-worker.txt" "$stage/mediahub" "$stage/mediahub.sha256" "$stage/start" "$stage/ffmpeg" "$stage/ffprobe" "$stage/yt-dlp"
    rmdir -- "$stage"
else
    mv -T -- "$stage" "$dest"
fi
test "$("$dest/start" revision)" = "$sha"
# Only the abandoned preflight directory for this identical CI artifact.
stale="$root/.runtime/.stage-53024699322-1"
if test -d "$stale" && test ! -L "$stale" && test ! -e "$stale/start" && \
   cmp -s "$stale/mediahub" "$dest/mediahub" && cmp -s "$stale/mediahub.sha256" "$dest/mediahub.sha256"; then
    for f in mediahub mediahub.sha256 install-extractor.sh requirements-worker.txt yt-dlp ffmpeg ffprobe; do
        rm -f -- "$stale/$f"
    done
    if test ! -L "$stale/src" && test ! -L "$stale/tests"; then
        rm -f -- "$stale/src/public_worker.py" "$stale/tests/worker_offline.py"
        rmdir -- "$stale/src" "$stale/tests" "$stale" || :
    fi
fi
echo 'Ready to switch. The active command and production database were not changed.'
