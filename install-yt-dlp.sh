#!/usr/bin/env bash
set -euo pipefail
dest=${1:-bin}
case "$(uname -m)" in
  x86_64) file=yt-dlp_linux; sha=58162f9bfdc27458ea47bfcb311cf47028f17d8154a8bf7d689861d46399230a ;;
  aarch64|arm64) file=yt-dlp_linux_aarch64; sha=b16e4dab368a816cd05d477d698a605a6ae87ccee1c8ffd38fa21d7254141fcc ;;
  *) echo 'Unsupported Linux architecture' >&2; exit 1 ;;
esac
mkdir -p "$dest"
tmp=$(mktemp "$dest/.yt-dlp.XXXXXX")
trap 'rm -f "$tmp"' EXIT
local_file="${YT_DLP_LOCAL_DIR:-}/$file"
if [[ -n "${YT_DLP_LOCAL_DIR:-}" && -f "$local_file" ]]; then
  cp -- "$local_file" "$tmp"
else
  url="https://github.com/yt-dlp/yt-dlp/releases/download/2026.08.19/$file"
  for attempt in {1..10}; do
    if curl --fail --silent --show-error --location --connect-timeout 30 \
      --continue-at - "$url" -o "$tmp"; then
      break
    fi
    if (( attempt == 10 )); then echo 'yt-dlp download failed' >&2; exit 1; fi
    sleep 5
  done
fi
printf '%s  %s\n' "$sha" "$tmp" | sha256sum -c -
chmod 755 "$tmp"
mv -fT "$tmp" "$dest/yt-dlp"
