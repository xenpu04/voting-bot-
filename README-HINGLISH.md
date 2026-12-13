# ZEVIX — Complete Test Bot + Creator Mini App

Ye monorepo original Telegram Voting/Giveaway Bot aur Creator Mini App ko alag services ke roop mein rakhta hai. Isme uploaded source bundle ka Bot, patches ke integrated changes, Creator backend/frontend aur tests hain.

**Fresh isolated test environment:** production token, production database, active giveaways, private backup key aur real user data included nahi hain.

## Layout

- `bot/` — Telegram handlers, persistent storage/recovery, giveaway/voting, membership, moderation, host/Owner tools, exports, Premium controls, backup/health, tests, Dockerfile.
- `creator/` — FastAPI backend, responsive Telegram Mini App, Bot event-ingest API, tests, Dockerfile.
- `FEATURE-MATRIX-HINGLISH.md` — features aur boundaries.
- `RAILWAY-DEPLOY-HINGLISH.md` — two-service Railway deployment.
- `TEST-REPORT.md` — checks and limitations.
- `SAFE-CUTOVER-HINGLISH.md` — production migration safety.

## Important product rules

- Bot database is authoritative for campaigns, entries and votes; Creator is a read/projection layer.
- Channel Vote deep link opens Bot DM. The Bot validates context, checks membership, asks for confirmation, then records the vote.
- Mini App does not cast votes and has no Multi ON/OFF control.
- Host chooses single/multi mode per new giveaway. ON = one vote per contestant/account; OFF = one total vote/account/campaign.
- Unknown membership/API failure never becomes a vote; user is asked to retry.
- Mini App profile auto-detects Telegram context; backend silently verifies signed launch data. There is no email/password login form.
- Payments are disabled by default. Do not enable for testing without a separate decision.

## Railway deployment

Create two services from the same repository:

- Bot root directory `/bot`; persistent volume `/app/runtime_cache`; exactly one polling replica.
- Creator root directory `/creator`; persistent volume `/srv/zevix/data`.

Set each service's own environment variables using its `.env.example` as a checklist. Do not commit secrets. Set the same test-only Bot token in Bot `BOT_TOKEN` and Creator `ZEVIX_SYSTEM_BOT_TOKEN`; use a separate random event-ingest secret in `CREATOR_EVENT_INGEST_KEY` and `ZEVIX_EVENT_INGEST_KEY`. Keep `PAYMENTS_ENABLED=false`.

See `RAILWAY-DEPLOY-HINGLISH.md` for the detailed instructions.

## Local tests

- Bot: `cd bot && pip install -r requirements.txt && pytest -q`
- Creator: `cd creator && pip install -r requirements.txt && pytest -q`
- Creator JS syntax: `node --check creator/app/static/app.js`

The prior local Bot test report used a temporary Telegram import shim because PTB was unavailable in that environment; real Telegram runtime/networking still needs test-bot verification. Creator backend tests passed.

## Safety

Do not replace the production bot or mount its storage volume with this project. Do not run two pollers for one token or enable a webhook for the central polling token. Active production giveaways need a separate backup/restore rehearsal and explicit cutover. See `SAFE-CUTOVER-HINGLISH.md`.