# ZEVIX Voting Bot + Creator Mini App

This repository is the source tree for the ZEVIX Telegram voting/giveaway Bot and its Creator Mini App. The Bot owns the authoritative campaign, participant and vote records. The Mini App reads synchronized data and never submits votes.

## Current source layout

- \`bot/\` — Telegram Bot application, handlers, services, persistent snapshot storage, security, tests, Docker and Railway config.
- \`creator/\` — FastAPI Creator API and responsive Telegram Mini App, tests, Docker and Railway config.
- \`docs/\` — screenshots, flows, feature catalogue, architecture and test policy.
- \`.github/workflows/tests.yml\` — separate Bot, Creator and JavaScript CI jobs.

## Important product rules

1. Channel Vote button opens the Bot with a campaign/entry deep link.
2. User confirms the selected entry in the Bot private chat.
3. Required channel membership is checked before vote insertion. API timeout/unknown is not a confirmed non-member.
4. Single-vote or multi-choice is selected by the host for each new giveaway and stored on that campaign. It cannot be changed silently after publication.
5. Duplicate votes are rejected using the campaign's configured mode and persistent uniqueness.
6. The Mini App automatically detects Telegram profile context; it has no visible email/password or separate Telegram login form.
7. The Mini App contains no vote-submission endpoint.
8. Public contestant cards and shared moderation alerts must not expose numeric Telegram IDs/full private details.
9. AI uncertainty or provider outage sends entries to manual review; it never auto-approves.
10. Payments/wallet/credits/external bot connection stay disabled until explicitly configured and verified.

## Deploy two Railway services from this repository

### Service A — Bot
- Root directory: \`/bot\`
- Dockerfile: \`Dockerfile\`
- Start command: \`python main.py\`
- Attach a persistent volume mounted at \`/data\`.
- Replicas: **1** for a single Bot token (long polling).
- Variables: copy names from \`bot/.env.example\`.

Required:
- \`BOT_TOKEN\`: separate BotFather test token.
- \`OWNER_ID\`: numeric Telegram ID of the Main Owner.
- \`STORAGE_CHAT_ID\`: private storage chat/channel where the Bot is allowed to post.
- \`BACKUP_ENCRYPTION_KEY\`: a newly generated Fernet key, stored only in Railway Variables.
- \`CREATOR_WEBAPP_URL\`: Creator HTTPS domain.
- \`CREATOR_API_URL\`: same Creator HTTPS base URL.
- \`CREATOR_EVENT_INGEST_KEY\`: long random secret, shared with Creator.

Optional:
- \`GROQ_API_KEYS\`: Groq API keys. Without them, AI moderation returns manual review/uncertain.
- \`REQUIRED_CHANNEL\`, \`MODERATION_ALERT_CHAT_ID\`, \`MODERATION_LOG_CHAT_ID\`.

### Service B — Creator Mini App
- Root directory: \`/creator\`
- Dockerfile: \`Dockerfile\`
- HTTP port: Railway \`$PORT\` (container default 8080).
- Attach a persistent volume mounted at \`/srv/zevix/data\`.
- Variables: copy names from \`creator/.env.example\`.
- \`BOT_TOKEN\` must be the same test Bot token, used only for Telegram WebApp launch-data signature validation.
- \`OWNER_IDS\` must contain the Main Owner numeric ID.
- \`CREATOR_EVENT_INGEST_KEY\` must exactly match the Bot service value.

After Creator gets an HTTPS domain:
1. Set \`CREATOR_WEBAPP_URL\` and \`CREATOR_API_URL\` in the Bot service.
2. Set the Creator service's \`BOT_USERNAME\` and \`BOT_TOKEN\`.
3. Configure the domain for the Web App in BotFather.
4. Redeploy Bot once to enable the Mini App button.

## Local development

### Bot
\`\`\`bash
cd bot
python -m venv .venv
# activate the venv
pip install -r requirements.txt
cp .env.example .env
python main.py
\`\`\`

### Creator
\`\`\`bash
cd creator
python -m venv .venv
# activate the venv
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8080
\`\`\`

Run tests:
\`\`\`bash
cd bot && pytest -q
cd ../creator && pytest -q
node --check creator/app/static/app.js
\`\`\`

## Secrets and data safety

Never commit \`.env\`, tokens, provider keys, Fernet keys, databases, snapshots, logs or private participant data. The included \`.gitignore\` files exclude common secret/runtime patterns. Use a separate test Bot and fresh database. Do not run the production Bot token in two polling processes or in polling and webhook mode simultaneously.

## Feature status

See:
- [Feature matrix](docs/FEATURE-MATRIX.md)
- [Screenshot observations](docs/SCREENSHOT-OBSERVATIONS.md)
- [User flows](docs/USER-FLOWS.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Security](docs/SECURITY.md)
- [Test plan](docs/TEST-PLAN.md)
- [Screenshots still needed](docs/OPEN-QUESTIONS.md)

This is a test release until a live test Bot, channels, Groq account and Railway persistent volumes have been verified.
