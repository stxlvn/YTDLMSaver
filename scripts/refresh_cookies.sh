#!/bin/sh
# Стабильная обёртка для cron: не зависит от CWD и от того, где venv.
# Блокировка общая с deploy_cookies.sh: профиль Firefox нельзя открыть дважды.
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
exec flock -w 300 "${TMPDIR:-/tmp}/ytdlmsaver-cookies.lock" "$DIR/venv/bin/python" "$DIR/scripts/refresh_cookies.py"
