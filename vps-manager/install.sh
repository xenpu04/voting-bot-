#!/usr/bin/env bash
set -euo pipefail
umask 077
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run this installer as root." >&2
  exit 1
fi
if ! grep -qi 'ubuntu' /etc/os-release 2>/dev/null; then
  echo "This installer is intended for Ubuntu." >&2
  exit 1
fi
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="$(cat "$SCRIPT_DIR/VERSION" 2>/dev/null || true)"
if [[ "$VERSION" != "0.3.6" ]]; then
  echo "Unexpected ZEVIX package version: ${VERSION:-missing}." >&2
  exit 1
fi
for file in server.py oauth_auth.py platform_api.py platform_adapters.py dashboard.html platform.html requirements.txt start.sh stop.sh; do
  [[ -f "$SCRIPT_DIR/$file" && ! -L "$SCRIPT_DIR/$file" ]] || { echo "Required package file is missing or unsafe: $file" >&2; exit 1; }
done

BASE_DIR="/opt/zevix-vps-manager"
STATE_DIR="/root/.zevix-vps-manager"
LOG_DIR="/var/log/zevix-vps-manager"
BACKUP_DIR="/var/backups/zevix-vps-manager"
mkdir -p "$BASE_DIR" "$STATE_DIR" "$LOG_DIR" "$BACKUP_DIR" "$STATE_DIR/ssh_keys" /var/www /srv/zevix
for path in "$STATE_DIR" "$STATE_DIR/ssh_keys" "$LOG_DIR" "$BACKUP_DIR"; do
  [[ ! -L "$path" && -d "$path" && "$(stat -c %u "$path")" == "0" ]] || { echo "Unsafe or non-root-owned directory: $path" >&2; exit 1; }
done
chmod 700 "$STATE_DIR" "$STATE_DIR/ssh_keys" "$LOG_DIR" "$BACKUP_DIR"
for log_file in "$LOG_DIR/server.log" "$LOG_DIR/tunnel.log"; do
  if [[ -L "$log_file" ]]; then echo "Refusing symbolic-link log file: $log_file" >&2; exit 1; fi
  if [[ -e "$log_file" ]]; then
    [[ -f "$log_file" && "$(stat -c %u "$log_file")" == "0" ]] || { echo "Existing log must be a root-owned regular file: $log_file" >&2; exit 1; }
    chmod 600 "$log_file"
  fi
done

# Preserve the existing owner and token settings; never overwrite a real secret.
if [[ ! -s "$STATE_DIR/api-token" ]]; then
  python3 -c 'import secrets; print(secrets.token_urlsafe(48))' > "$STATE_DIR/api-token"
fi
if [[ ! -s "$STATE_DIR/owner-email" ]]; then
  OWNER_EMAIL="${ZEVIX_OWNER_EMAIL:-}"
  [[ "$OWNER_EMAIL" =~ ^[A-Za-z0-9._%+-]+@gmail\.com$ ]] || {
    echo "Set ZEVIX_OWNER_EMAIL to the verified owner Gmail before a fresh install; no default owner is configured." >&2
    exit 1
  }
  printf '%s\n' "$OWNER_EMAIL" > "$STATE_DIR/owner-email"
fi
for cfg in google-client-id google-client-secret; do
  if [[ ! -e "$STATE_DIR/$cfg" ]]; then install -m 600 /dev/null "$STATE_DIR/$cfg"; fi
  [[ ! -L "$STATE_DIR/$cfg" && -f "$STATE_DIR/$cfg" && "$(stat -c %u "$STATE_DIR/$cfg")" == "0" ]] || { echo "Unsafe Google OAuth configuration file: $cfg" >&2; exit 1; }
  chmod 600 "$STATE_DIR/$cfg"
done
if [[ ! -s "$STATE_DIR/platform-data-key" ]]; then
  python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$STATE_DIR/platform-data-key"
fi
if [[ ! -s "$STATE_DIR/oauth-login-secret" ]]; then
  python3 -c 'import secrets; print(secrets.token_urlsafe(48))' > "$STATE_DIR/oauth-login-secret"
fi
chmod 600 "$STATE_DIR/api-token" "$STATE_DIR/owner-email" "$STATE_DIR/platform-data-key" "$STATE_DIR/oauth-login-secret"

# Stage OS dependencies while the current ZEVIX process is still serving.
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 python3-venv python3-pip curl ca-certificates openssh-client git

if ! command -v cloudflared >/dev/null 2>&1; then
  ARCH="$(dpkg --print-architecture)"
  case "$ARCH" in
    amd64) CF_ASSET="cloudflared-linux-amd64.deb" ;;
    arm64) CF_ASSET="cloudflared-linux-arm64.deb" ;;
    *) echo "Unsupported cloudflared architecture: $ARCH" >&2; exit 1 ;;
  esac
  RELEASE_INFO="$(curl -fsSL --retry 3 https://api.github.com/repos/cloudflare/cloudflared/releases/latest)"
  mapfile -t RELEASE_DATA < <(printf '%s' "$RELEASE_INFO" | python3 -c '
import json, re, sys
release=json.load(sys.stdin)
name=sys.argv[1]
asset=next((x for x in release.get("assets", []) if x.get("name")==name), None)
if not asset: raise SystemExit("Cloudflared release asset not found.")
digest=asset.get("digest", "")
if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest): raise SystemExit("No published SHA-256 digest; refusing unverified Cloudflared install.")
print(release.get("tag_name", "")); print(digest.split(":", 1)[1])
' "$CF_ASSET")
  [[ "${#RELEASE_DATA[@]}" -eq 2 && -n "${RELEASE_DATA[0]}" ]] || { echo "Unable to verify Cloudflared release metadata." >&2; exit 1; }
  CF_TAG="${RELEASE_DATA[0]}"; CF_SHA="${RELEASE_DATA[1]}"; DEB_PATH="/tmp/${CF_ASSET}"
  curl -fL --retry 3 "https://github.com/cloudflare/cloudflared/releases/download/${CF_TAG}/${CF_ASSET}" -o "$DEB_PATH"
  echo "${CF_SHA}  ${DEB_PATH}" | sha256sum -c -
  apt-get install -y "$DEB_PATH"
  rm -f "$DEB_PATH"
fi

# Install dependencies into a temporary virtual environment and import the full app
# against a disposable state directory. This catches dependency/route startup issues
# before touching the running server or the customer's production database.
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
NEXT_VENV="$BASE_DIR/.venv.next.$STAMP"
PREFLIGHT_STATE="$(mktemp -d /tmp/zevix-preflight.XXXXXX)"
chmod 700 "$PREFLIGHT_STATE"
cp "$STATE_DIR/owner-email" "$PREFLIGHT_STATE/owner-email"
cp "$STATE_DIR/platform-data-key" "$PREFLIGHT_STATE/platform-data-key"
cp "$STATE_DIR/api-token" "$PREFLIGHT_STATE/api-token"
cp "$STATE_DIR/oauth-login-secret" "$PREFLIGHT_STATE/oauth-login-secret"
chmod 600 "$PREFLIGHT_STATE/owner-email" "$PREFLIGHT_STATE/platform-data-key" "$PREFLIGHT_STATE/api-token" "$PREFLIGHT_STATE/oauth-login-secret"
cleanup_preflight() { rm -rf -- "$PREFLIGHT_STATE"; }
trap cleanup_preflight EXIT
[[ ! -e "$NEXT_VENV" && ! -L "$NEXT_VENV" ]] || { echo "Staging venv path already exists." >&2; exit 1; }
python3 -m venv "$NEXT_VENV"
"$NEXT_VENV/bin/pip" install --disable-pip-version-check -r "$SCRIPT_DIR/requirements.txt"
PYTHONPATH="$SCRIPT_DIR" ZEVIX_STATE_DIR="$PREFLIGHT_STATE" ZEVIX_PUBLIC_BASE_URL="https://preflight.invalid" "$NEXT_VENV/bin/python" - <<'PY'
import importlib
for name in ("mcp", "uvicorn", "httpx", "jwt", "cryptography", "server"):
    importlib.import_module(name)
import server
assert getattr(server, "app", None) is not None, "ASGI app was not created"
print("Application import and route-registration preflight: OK")
PY
cleanup_preflight
trap - EXIT

# Snapshot the current code for manual rollback. Do not include secrets or venvs.
ROLLBACK="$BACKUP_DIR/code-before-v0.3.6-$STAMP.tar.gz"
OLD_FILES=()
for name in VERSION server.py oauth_auth.py platform_api.py platform_adapters.py dashboard.html platform.html requirements.txt start.sh stop.sh; do
  [[ -f "$BASE_DIR/$name" && ! -L "$BASE_DIR/$name" ]] && OLD_FILES+=("$name")
done
if [[ "${#OLD_FILES[@]}" -gt 0 ]]; then
  tar -C "$BASE_DIR" -czf "$ROLLBACK" "${OLD_FILES[@]}"
  chmod 600 "$ROLLBACK"
fi

STAGE_DIR="$BASE_DIR/.release-stage-$STAMP"
[[ ! -e "$STAGE_DIR" && ! -L "$STAGE_DIR" ]] || { echo "Unsafe release staging path exists." >&2; exit 1; }
mkdir -m 700 "$STAGE_DIR"
for name in VERSION server.py oauth_auth.py platform_api.py platform_adapters.py dashboard.html platform.html requirements.txt start.sh stop.sh; do
  install -m 640 "$SCRIPT_DIR/$name" "$STAGE_DIR/$name"
done

OLD_VENV="$BASE_DIR/.venv.rollback-$STAMP"
HAD_OLD_VENV=0
STOPPED=0
ROLLBACK_IN_PROGRESS=0
rollback_on_error() {
  local status=$?
  if [[ "$status" -ne 0 && "$STOPPED" -eq 1 && "$ROLLBACK_IN_PROGRESS" -eq 0 ]]; then
    ROLLBACK_IN_PROGRESS=1
    echo "Upgrade failed after stopping the old service; attempting automatic rollback." >&2
    bash "$BASE_DIR/stop.sh" >/dev/null 2>&1 || true
    if [[ -f "$ROLLBACK" ]]; then tar -xzf "$ROLLBACK" -C "$BASE_DIR" || true; fi
    if [[ "$HAD_OLD_VENV" -eq 1 && -d "$OLD_VENV" && ! -L "$OLD_VENV" ]]; then
      rm -rf -- "$BASE_DIR/.venv"
      mv "$OLD_VENV" "$BASE_DIR/.venv" || true
    fi
    if [[ -x "$BASE_DIR/start.sh" ]]; then
      bash "$BASE_DIR/start.sh" || echo "Automatic rollback restart failed. Keep this terminal output and do not delete the rollback archive." >&2
    fi
  fi
  exit "$status"
}
trap rollback_on_error EXIT

# Only now, after the staged environment and full application import pass, stop ZEVIX.
if [[ -x "$BASE_DIR/stop.sh" && ! -L "$BASE_DIR/stop.sh" ]]; then
  bash "$BASE_DIR/stop.sh"
else
  bash "$SCRIPT_DIR/stop.sh"
fi
STOPPED=1

if [[ -d "$BASE_DIR/.venv" && ! -L "$BASE_DIR/.venv" ]]; then
  mv "$BASE_DIR/.venv" "$OLD_VENV"
  HAD_OLD_VENV=1
elif [[ -e "$BASE_DIR/.venv" || -L "$BASE_DIR/.venv" ]]; then
  echo "Existing venv path is not a safe real directory." >&2
  exit 1
fi
mv "$NEXT_VENV" "$BASE_DIR/.venv"
for name in VERSION server.py oauth_auth.py platform_api.py platform_adapters.py dashboard.html platform.html requirements.txt; do
  install -m 640 "$STAGE_DIR/$name" "$BASE_DIR/$name"
done
install -m 750 "$STAGE_DIR/start.sh" "$BASE_DIR/start.sh"
install -m 750 "$STAGE_DIR/stop.sh" "$BASE_DIR/stop.sh"
chmod 750 "$BASE_DIR"
rm -rf -- "$STAGE_DIR"

bash "$BASE_DIR/start.sh"
STOPPED=0
trap - EXIT
if [[ "$HAD_OLD_VENV" -eq 1 ]]; then rm -rf -- "$OLD_VENV"; fi

echo
echo "ZEVIX v0.3.6 upgrade completed."
echo "Code rollback snapshot: ${ROLLBACK:-none}"
echo "Existing API token, Google config, OAuth keys, owner allowlist and platform database were preserved."
echo "Live Google/OIDC, merchant, compute, WAF and off-site storage integrations still require external configuration."
