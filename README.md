# ZEVIX source monorepo

This repository contains three independent applications. They share source control, not runtime processes or credentials.

## Applications

| Directory | Purpose | Deployment unit |
|---|---|---|
| `bot/` | Telegram voting / giveaway bot; owns campaign, participant and vote state | One polling worker, exactly one replica per bot token |
| `creator/` | Creator Mini App and API; read projection / creator interface | Independent HTTPS web service |
| `vps-manager/` | Personal VPS control-plane / MCP bridge | Separate owner-managed service; not a customer hosting platform |

The Bot remains authoritative for votes. Creator reads synchronized Bot events and has no endpoint or UI for submitting votes. The Mini App validates Telegram WebApp launch data server-side. Keep the three applications' credentials and databases separate.

## Local source validation

Python 3.12 is the release target. Install each service's development requirements from its own folder:

```bash
python -m pip install -r bot/requirements-dev.txt
(cd bot && python -m pytest -q)
python -m pip install -r creator/requirements-dev.txt
(cd creator && PYTHONPATH=. python -m pytest -q)
python -m pip install -r vps-manager/requirements-dev.txt
(cd vps-manager && python -m pytest -q tests)
node --check creator/app/static/app.js
python -m compileall -q bot creator vps-manager
```

GitHub Actions runs the same independent suites and Docker builds on pushes and pull requests.

## Performance and editor setup

See docs/SCALABILITY-AND-EDITOR-SETUP.md for the bounded update-processing design, Pylance/Pyright configuration, current capacity limits and required load-test gates. The current in-memory/full-snapshot store is not certified for very large concurrent voting workloads.

## Test deployment: Railway

Connect this repository to Railway as **two separate services**. Do not create a single service at the repository root.

### 1. Telegram Bot

- Root directory: `/bot`
- Builder: Dockerfile
- Dockerfile: `bot/Dockerfile`
- Replicas: **1 only**; do not run polling and webhook mode for the same token.
- Persistent volume: `/app/runtime_cache`
- Set the variables from `bot/.env.example` in Railway Variables. At minimum configure `BOT_TOKEN`, `OWNER_ID`, `STORAGE_CHAT_ID`, `REQUIRED_CHANNEL_USERNAME`, `PAYMENTS_ENABLED=false`, and a new test-only `BACKUP_ENCRYPTION_KEY`.
- For Creator sync, set `CREATOR_API_URL`, `CREATOR_WEBAPP_URL` and `CREATOR_EVENT_INGEST_KEY` to the matching Creator service values.

### 2. Creator Mini App / API

- Root directory: `/creator`
- Builder: Dockerfile
- Dockerfile: `creator/Dockerfile`
- Public domain: issue a stable HTTPS domain.
- Persistent volume: `/srv/zevix/data`
- Set the variables from `creator/.env.example`; configure `ZEVIX_SYSTEM_BOT_TOKEN`, `ZEVIX_SYSTEM_BOT_USERNAME`, `ZEVIX_MASTER_OWNER_TG_ID`, `ZEVIX_BOT_TOKEN_ENCRYPTION_KEY`, `ZEVIX_EVENT_INGEST_KEY` and `ZEVIX_PUBLIC_BASE_URL`.
- Use the same random event-ingest secret in Creator `ZEVIX_EVENT_INGEST_KEY` and Bot `CREATOR_EVENT_INGEST_KEY`.
- Health endpoint: `/api/health`.

Create a **new test bot**, private test channel, test storage chat and test review chat before the first deploy. Add the bot with only the required permissions. Generate separate test-only Fernet keys for Bot backups and Creator bot-token encryption. Generate a third unrelated random value for event ingestion. Do not reuse the supplied VPS backup key in this repository or a test deployment.

### 3. VPS Manager

`vps-manager/` is not a Railway sidecar for the Bot. It has its own installer, OAuth configuration, root-only state and separate release requirements. The README and `PRODUCTION_RELEASE_CHECKLIST.md` explain that isolated customer compute, public hosting, merchant/payment verification, MFA, external key management, off-site backups and high availability are not complete. Do not advertise these disabled capabilities as available. A fresh install requires the operator to configure a verified owner Gmail via `ZEVIX_OWNER_EMAIL`; the code no longer seeds an unrelated owner account.

## Local Docker Compose

1. Copy `bot/.env.example` to `bot/.env` and `creator/.env.example` to `creator/.env`.
2. Fill them with a new test bot token, numeric owner ID, private test channel IDs and fresh test-only keys.
3. Set Bot `CREATOR_API_URL=http://creator:8000`, Creator `ZEVIX_PUBLIC_BASE_URL` to the HTTPS origin used by Telegram, and use the same event-ingest secret on both sides.
4. Run `docker compose -f compose.yaml up --build`.

The Bot does not depend on Creator being available to accept votes; outbox synchronization can retry when Creator returns.

## CI and deployment boundary

`.github/workflows/ci.yml` verifies tests, syntax and service Docker builds. CI does not deploy automatically. Actual deployment requires the operator's Railway account or VPS access, approved environment variables and persistent volumes. Live Telegram API, Groq account/model availability, webhook/domain setup, database restore and production cutover must be tested separately.

## Security

- Never commit `.env`, Telegram/Groq tokens, Fernet keys, private keys, OAuth client secrets, owner allowlists, API tokens, databases, backups, logs or real participant records.
- The existing test bot default disables payments. Do not enable payments during test deployment.
- Keep the Bot at one polling replica and preserve `/app/runtime_cache` between restarts.
- Keep Creator's `/srv/zevix/data` volume persistent.
- Do not place `vps-manager`'s OAuth or root-only state under a public web root.
- See `SAFE-CUTOVER-HINGLISH.md` and the service-specific READMEs before a production migration.
