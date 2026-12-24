#!/bin/bash
# Ставится в системный cron раз в минуту:
#   * * * * * /root/ReSave/scripts/deploy_cookies.sh
#
# Забирает вручную экспортированные cookies из ~/Downloads, кладёт их туда,
# где их ждёт бот, и засевает профиль keep-alive. Исходники удаляются, чтобы
# не копировать повторно; негодный экспорт остаётся рядом как *.rejected.
set -eu

RESAVE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DOWNLOADS="${HOME}/Downloads"
LOG=/var/log/cookies_update.log
PY="$RESAVE_DIR/venv/bin/python"

[ -f "$DOWNLOADS/cookies.txt" ] || [ -f "$DOWNLOADS/yt_cookies.txt" ] || exit 0

# Профиль Firefox нельзя открыть дважды — ждём, если работает refresh_cookies.sh.
exec 9>"${TMPDIR:-/tmp}/ytdlmsaver-cookies.lock"
flock -w 50 9 || exit 0   # следующая минута попробует снова

deploy_one() {
    src="$DOWNLOADS/$1"
    dst="$RESAVE_DIR/$1"
    [ -f "$src" ] || return 0
    if [ "$1" = cookies.txt ]; then
        # Общий файл: заменяем только сайты из экспорта, а не всё подряд.
        if ! "$PY" "$RESAVE_DIR/scripts/cookie_file.py" "$src" "$dst" >> "$LOG" 2>&1; then
            mv -f "$src" "$src.rejected"
            echo "$(date -Is) $1 rejected" >> "$LOG"
            return 0
        fi
    else
        install -m 600 "$src" "$dst"
    fi
    rm -f "$src"
    echo "$(date -Is) $1 updated" >> "$LOG"
    "$PY" "$RESAVE_DIR/scripts/seed_cookie_profile.py" "$2" >> "$LOG" 2>&1 ||
        echo "$(date -Is) $2: не удалось засеять профиль" >> "$LOG"
}

deploy_one cookies.txt instagram      # Instagram (общий cookies.txt)
deploy_one yt_cookies.txt youtube     # YouTube 18+ (опционально)
