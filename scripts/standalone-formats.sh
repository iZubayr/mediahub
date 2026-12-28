#!/usr/bin/env bash
# Call yt-dlp directly. Never run the bot or request media bytes.
set -euo pipefail
revision=$1
item=$2
[[ "$revision" =~ ^[0-9a-f]{40}$ && "$item" =~ ^[a-zA-Z0-9_-]{11}$ ]]
test "$PWD" = "$HOME/mediahub"
tool="$PWD/.runtime/rust-$revision/yt-dlp"
test -x "$tool"
printf 'CHECK standalone yt-dlp '
"$tool" --version
probe() {
    local name=$1 id=$2 status
    shift 2
    printf 'CHECK %s\n' "$name"
    set +e
    LC_ALL=C.UTF-8 timeout 60 "$tool" --ignore-config --no-cache-dir --no-update --no-check-formats --skip-download --socket-timeout 12 --retries 1 --extractor-retries 1 "$@" -- "https://www.youtube.com/watch?v=$id" 2>&1 |
    awk '
        /ERROR:/ {
            line=$0
            gsub(/[0-9A-Za-z_-]{11}: /, "", line)
            sub(/\. Use .*/, ".", line)
            sub(/https?:.*/, "", line)
            print "CHECK",substr(line,1,148)
        }
        /audio only/ && /https/ {count+=1}
        /^SELECTED [0-9]+ [a-z0-9]+ https/ {print "CHECK",$0}
        END {print "CHECK listed HTTPS audio formats:",count+0}
    '
    status=${PIPESTATUS[0]}
    set -e
    printf 'CHECK %s exit=%d\n' "$name" "$status"
}
probe selected_formats "$item" -F
probe selected_simulation "$item" --simulate --no-playlist -f 'bestaudio[protocol=https]' --print 'SELECTED %(format_id)s %(ext)s %(protocol)s'
probe control_formats jNQXAC9IVRw -F
