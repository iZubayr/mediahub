#!/usr/bin/env bash
# Optional, separate process. Never deregister a cloud bot automatically.
set -euo pipefail
: "${TELEGRAM_API_ID:?Set the Telegram application ID in the server environment}"
: "${TELEGRAM_API_HASH:?Set the Telegram application hash in the server environment}"
port=${LOCAL_BOT_API_PORT:-8081}
[[ $port =~ ^[1-9][0-9]{0,4}$ ]] && (( port <= 65535 )) || { echo 'Invalid LOCAL_BOT_API_PORT' >&2; exit 1; }
umask 077
data=${LOCAL_BOT_API_DIR:-"$HOME/.local/share/mediahub-bot-api"}
mkdir -p -- "$data" "$data/tmp"
exec telegram-bot-api --local --http-ip-address=127.0.0.1 --http-port="$port" --dir="$data" --temp-dir="$data/tmp"
