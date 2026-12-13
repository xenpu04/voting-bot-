#!/usr/bin/env bash
set -euo pipefail
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
BASE_DIR="/opt/zevix-vps-manager"
STATE_DIR="/root/.zevix-vps-manager"

process_matches() {
  local pid="$1" marker="$2" cmdline
  [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/cmdline" ]] || return 1
  cmdline="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
  [[ "$cmdline" == *"$marker"* ]]
}

for name in tunnel server; do
  pidfile="$STATE_DIR/${name}.pid"
  [[ -f "$pidfile" && ! -L "$pidfile" ]] || continue
  pid="$(cat "$pidfile" 2>/dev/null || true)"
  if [[ "$name" == "server" ]]; then
    marker="$BASE_DIR/server.py"
  else
    marker="cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8000"
  fi
  if process_matches "$pid" "$marker"; then
    kill -TERM "$pid" 2>/dev/null || true
    stopped=0
    for _ in $(seq 1 10); do
      if ! process_matches "$pid" "$marker"; then
        stopped=1
        break
      fi
      sleep 1
    done
    if [[ "$stopped" -ne 1 ]]; then
      echo "ZEVIX $name process (PID $pid) did not stop within 10 seconds. Do not reinstall yet." >&2
      exit 1
    fi
    echo "Stopped ZEVIX $name process (PID $pid)."
  else
    echo "Ignoring stale $name PID file; process identity does not match."
  fi
  rm -f "$pidfile"
done
