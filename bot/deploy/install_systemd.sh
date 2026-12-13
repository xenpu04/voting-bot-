#!/usr/bin/env bash
set -euo pipefail

# Run from an extracted project directory:
#   sudo bash deploy/install_systemd.sh /opt/zevix-voting-bot

APP_DIR="${1:-$(pwd)}"
APP_USER="${APP_USER:-zevixbot}"
SERVICE_NAME="${SERVICE_NAME:-zevix-voting-bot}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run as root: sudo bash deploy/install_systemd.sh /path/to/Giveaway-Bot" >&2
  exit 1
fi

if ! command -v apt-get >/dev/null 2>&1; then
  echo "This installer supports Ubuntu/Debian-based VPS images with apt-get." >&2
  exit 1
fi

APP_DIR="$(cd "${APP_DIR}" && pwd)"
if [[ ! -f "${APP_DIR}/main.py" || ! -f "${APP_DIR}/requirements.txt" ]]; then
  echo "The selected folder is not the bot project root (main.py / requirements.txt missing)." >&2
  exit 1
fi

if [[ ! -f "${APP_DIR}/.env" ]]; then
  if [[ -f "${APP_DIR}/.env.example" ]]; then
    cp "${APP_DIR}/.env.example" "${APP_DIR}/.env"
    chmod 600 "${APP_DIR}/.env"
  fi
  echo "Created .env from .env.example. Fill BOT_TOKEN, OWNER_ID, STORAGE_CHAT_ID and your AI key, then run this installer again." >&2
  exit 1
fi

for required in BOT_TOKEN OWNER_ID STORAGE_CHAT_ID; do
  if ! grep -Eq "^[[:space:]]*${required}=[^[:space:]]+" "${APP_DIR}/.env"; then
    echo "Required setting ${required} is empty in ${APP_DIR}/.env." >&2
    exit 1
  fi
done

apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y git python3 python3-venv python3-pip

if ! id "${APP_USER}" >/dev/null 2>&1; then
  useradd --system --home-dir "${APP_DIR}" --shell /usr/sbin/nologin "${APP_USER}"
fi

install -d -o "${APP_USER}" -g "${APP_USER}" "${APP_DIR}/runtime_cache"
chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"
chmod 600 "${APP_DIR}/.env"

runuser -u "${APP_USER}" -- python3 -m venv "${APP_DIR}/.venv"
runuser -u "${APP_USER}" -- "${APP_DIR}/.venv/bin/python" -m pip install --upgrade pip
runuser -u "${APP_USER}" -- "${APP_DIR}/.venv/bin/pip" install -r "${APP_DIR}/requirements.txt"

cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<UNIT
[Unit]
Description=ZEVIX Voting Bot (Telegram Giveaway & Voting)
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=${APP_USER}
Group=${APP_USER}
WorkingDirectory=${APP_DIR}
EnvironmentFile=${APP_DIR}/.env
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=${APP_DIR}/.venv/bin/python ${APP_DIR}/main.py
Restart=always
RestartSec=5
KillSignal=SIGINT
TimeoutStopSec=45
UMask=0077
NoNewPrivileges=true
ProtectSystem=full
ReadWritePaths=${APP_DIR}/runtime_cache

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now "${SERVICE_NAME}.service"

echo
echo "Installed and started ${SERVICE_NAME}.service"
echo "Status:  sudo systemctl status ${SERVICE_NAME}"
echo "Logs:    sudo journalctl -u ${SERVICE_NAME} -f"
echo "Restart: sudo systemctl restart ${SERVICE_NAME}"
echo "Keep ${APP_DIR}/runtime_cache on persistent disk; it contains the recovery snapshot."
