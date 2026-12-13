#!/usr/bin/env bash
set -euo pipefail
APP_DIR="/opt/zevix-voting-bot"
SESSION="zevix-voting-bot"

if tmux has-session -t "$SESSION" 2>/dev/null; then
    echo "tmux session '$SESSION' already exists; not starting a duplicate."
    exit 0
fi

rm -f "$APP_DIR/.stop-bot"
tmux new-session -d -s "$SESSION" \
  "runuser -u zevixbot -- $APP_DIR/deploy/run_with_restart.sh"
sleep 2
echo "Started tmux session '$SESSION'. Check logs at /var/log/zevix-voting-bot/bot.log"
