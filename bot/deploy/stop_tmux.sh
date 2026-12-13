#!/usr/bin/env bash
set -euo pipefail
APP_DIR="/opt/zevix-voting-bot"
SESSION="zevix-voting-bot"

# The runner checks this marker after the Python child exits and will not loop.
touch "$APP_DIR/.stop-bot"
if tmux has-session -t "$SESSION" 2>/dev/null; then
    tmux send-keys -t "$SESSION" C-c || true
fi
sleep 2

# Clean up only processes belonging to this exact project path.
pkill -TERM -f '^/opt/zevix-voting-bot/.venv/bin/python /opt/zevix-voting-bot/main.py$' 2>/dev/null || true
pkill -TERM -f '^bash /opt/zevix-voting-bot/deploy/run_with_restart.sh$' 2>/dev/null || true
pkill -TERM -f '^runuser -u zevixbot -- /opt/zevix-voting-bot/deploy/run_with_restart.sh$' 2>/dev/null || true
if tmux has-session -t "$SESSION" 2>/dev/null; then
    tmux kill-session -t "$SESSION" || true
fi

echo "ZEVIX runner stop requested. Verify with pgrep and tmux ls."
