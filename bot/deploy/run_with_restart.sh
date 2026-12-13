#!/usr/bin/env bash
# Single-instance foreground runner for hosts where systemd is unavailable.
# Keep this script under tmux or the hosting provider's persistent start command.
set -u

APP_DIR="/opt/zevix-voting-bot"
LOG_DIR="/var/log/zevix-voting-bot"
LOG_FILE="$LOG_DIR/bot.log"
LOCK_FILE="/tmp/zevix-voting-bot.lock"
STOP_FILE="$APP_DIR/.stop-bot"
PYTHON="$APP_DIR/.venv/bin/python"

mkdir -p "$LOG_DIR" || exit 1
export PYTHONUNBUFFERED=1
export PYTHONDONTWRITEBYTECODE=1

# A process-level lock prevents a second tmux session or manual start from
# opening another Telegram getUpdates poller with the same bot token.
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    echo "[$(date -Is)] Another ZEVIX runner already holds the instance lock; exiting." >> "$LOG_FILE"
    exit 0
fi

cd "$APP_DIR" || exit 1
CHILD_PID=""

stop_runner() {
    echo "[$(date -Is)] Stop requested; shutting down ZEVIX Voting Bot." >> "$LOG_FILE"
    if [[ -n "$CHILD_PID" ]] && kill -0 "$CHILD_PID" 2>/dev/null; then
        kill -TERM "$CHILD_PID" 2>/dev/null || true
        wait "$CHILD_PID" 2>/dev/null || true
    fi
    exit 0
}
trap stop_runner TERM INT HUP

while [[ ! -e "$STOP_FILE" ]]; do
    echo "[$(date -Is)] Starting ZEVIX Voting Bot..." >> "$LOG_FILE"
    "$PYTHON" "$APP_DIR/main.py" >> "$LOG_FILE" 2>&1 &
    CHILD_PID=$!
    wait "$CHILD_PID"
    EXIT_CODE=$?
    CHILD_PID=""

    if [[ -e "$STOP_FILE" ]]; then
        break
    fi

    echo "[$(date -Is)] Bot exited with code $EXIT_CODE. Restarting in 5 seconds." >> "$LOG_FILE"
    sleep 5 &
    SLEEP_PID=$!
    wait "$SLEEP_PID" || true
done

echo "[$(date -Is)] ZEVIX Voting Bot runner stopped." >> "$LOG_FILE"
