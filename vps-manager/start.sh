#!/usr/bin/env bash
set -euo pipefail
umask 077
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
BASE_DIR="/opt/zevix-vps-manager"
STATE_DIR="/root/.zevix-vps-manager"
LOG_DIR="/var/log/zevix-vps-manager"
if [[ -L "$LOG_DIR" ]]; then
  echo "Refusing a symbolic-link ZEVIX log directory." >&2
  exit 1
fi
mkdir -p "$LOG_DIR"
if [[ ! -d "$LOG_DIR" || -L "$LOG_DIR" || "$(stat -c %u "$LOG_DIR")" != "0" ]]; then
  echo "ZEVIX log directory must be a real root-owned directory." >&2
  exit 1
fi
chmod 700 "$LOG_DIR"
for log_file in "$LOG_DIR/server.log" "$LOG_DIR/tunnel.log"; do
  if [[ -L "$log_file" ]]; then
    echo "Refusing a symbolic-link log file: $log_file" >&2
    exit 1
  fi
  if [[ -e "$log_file" ]]; then
    if [[ ! -f "$log_file" || "$(stat -c %u "$log_file")" != "0" ]]; then
      echo "Existing log must be a root-owned regular file: $log_file" >&2
      exit 1
    fi
    chmod 600 "$log_file"
  fi
done

if [[ ! -x "$BASE_DIR/.venv/bin/python" || ! -s "$STATE_DIR/api-token" || ! -s "$STATE_DIR/oauth-login-secret" || ! -s "$BASE_DIR/oauth_auth.py" || ! -s "$BASE_DIR/platform_api.py" || ! -s "$BASE_DIR/platform_adapters.py" || ! -s "$BASE_DIR/dashboard.html" || ! -s "$BASE_DIR/platform.html" ]]; then
  echo "ZEVIX VPS MANAGER v0.3.6 is not installed yet. Run install.sh first." >&2
  exit 1
fi
if ! command -v cloudflared >/dev/null 2>&1; then
  echo "cloudflared is not installed. Re-run install.sh." >&2
  exit 1
fi

process_matches() {
  local pid="$1" marker="$2" cmdline
  [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/cmdline" ]] || return 1
  cmdline="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
  [[ "$cmdline" == *"$marker"* ]]
}

# start.sh is also the documented manual restart command. Stop only our recorded
# server/tunnel processes first so the new Quick Tunnel hostname is unambiguous.
bash "$BASE_DIR/stop.sh"
cleanup_failed_start() {
  local status=$?
  if [[ "$status" -ne 0 ]]; then
    bash "$BASE_DIR/stop.sh" >/dev/null 2>&1 || true
  fi
  exit "$status"
}
trap cleanup_failed_start EXIT
: > "$LOG_DIR/tunnel.log"
TUNNEL_MARKER="cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8000"
nohup cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8000 --http-host-header 127.0.0.1:8000 </dev/null >> "$LOG_DIR/tunnel.log" 2>&1 &
echo "$!" > "$STATE_DIR/tunnel.pid"
chmod 600 "$STATE_DIR/tunnel.pid"

TUNNEL_URL=""
for _ in $(seq 1 45); do
  TUNNEL_URL="$(grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' "$LOG_DIR/tunnel.log" 2>/dev/null | tail -n 1 || true)"
  [[ -n "$TUNNEL_URL" ]] && break
  sleep 1
done
if [[ -z "$TUNNEL_URL" ]]; then
  echo "Cloudflare Quick Tunnel URL was not found. Recent tunnel log:" >&2
  tail -n 80 "$LOG_DIR/tunnel.log" 2>/dev/null || true
  exit 1
fi

# Bind the OAuth issuer/resource to the exact public tunnel origin.
TMP_BASE="$STATE_DIR/public-base-url.tmp"
printf '%s\n' "$TUNNEL_URL" > "$TMP_BASE"
chmod 600 "$TMP_BASE"
mv -f "$TMP_BASE" "$STATE_DIR/public-base-url"

nohup env ZEVIX_PUBLIC_BASE_URL="$TUNNEL_URL" "$BASE_DIR/.venv/bin/python" "$BASE_DIR/server.py" </dev/null >> "$LOG_DIR/server.log" 2>&1 &
echo "$!" > "$STATE_DIR/server.pid"
chmod 600 "$STATE_DIR/server.pid"

TOKEN="$(cat "$STATE_DIR/api-token")"
READY=0
for _ in $(seq 1 45); do
  if printf 'header = "Authorization: Bearer %s"\n' "$TOKEN" | curl --config - -fsS --max-time 4 http://127.0.0.1:8000/health >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 1
done
unset TOKEN
if [[ "$READY" -ne 1 ]]; then
  echo "MCP server did not become ready. Recent server log:" >&2
  tail -n 80 "$LOG_DIR/server.log" 2>/dev/null || true
  exit 1
fi

META="$(curl -fsS --max-time 10 http://127.0.0.1:8000/.well-known/oauth-authorization-server)"
printf '%s' "$META" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d.get("authorization_endpoint") and d.get("token_endpoint"); assert d.get("code_challenge_methods_supported") == ["S256"]; assert d.get("token_endpoint_auth_methods_supported") == ["private_key_jwt"]; assert d.get("client_id_metadata_document_supported") is True; assert d.get("authorization_response_iss_parameter_supported") is True; print("OAuth discovery: OK")'
RESOURCE_META="$(curl -fsS --max-time 10 http://127.0.0.1:8000/.well-known/oauth-protected-resource)"
printf '%s' "$RESOURCE_META" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d.get("resource", "").startswith("https://"); assert d.get("authorization_servers"); print("Protected-resource metadata: OK")'

HOST="${TUNNEL_URL#https://}"
echo
echo "============================================================"
echo "ZEVIX VPS MANAGER v0.3.6 bridge is running."
echo "Plugin host value : $HOST"
echo "MCP endpoint      : $TUNNEL_URL/mcp"
echo "OAuth issuer      : $TUNNEL_URL"
echo "OAuth discovery   : $TUNNEL_URL/.well-known/oauth-authorization-server"
echo "Owner dashboard   : $TUNNEL_URL/dashboard"
echo "Customer platform : $TUNNEL_URL/platform"
echo "Public status     : $TUNNEL_URL/status"
echo "Google OAuth URI  : $TUNNEL_URL/platform/auth/callback"
echo "Health endpoint   : $TUNNEL_URL/health (legacy bearer token)"
echo "OAuth login secret: $STATE_DIR/oauth-login-secret (ChatGPT MCP consent only)"
echo "Google client ID  : $STATE_DIR/google-client-id (configure locally)"
echo "Google secret     : $STATE_DIR/google-client-secret (configure locally)"
echo
echo "The OAuth login secret is displayed only when you read it locally."
echo "Never paste it into ChatGPT or send it to anyone."
echo "MCP listens only on localhost; the tunnel is outbound."
echo "Register the exact Google OAuth redirect URI in Google Cloud Console."
echo "Quick Tunnel is temporary; use a stable named tunnel/domain for production."
echo "============================================================"
trap - EXIT
