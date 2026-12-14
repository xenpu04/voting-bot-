# Railway Deployment — ZEVIX Test Bot (Hinglish)

**Goal:** new BotFather test bot + Creator Mini App in one Railway project. Do not use the production bot token or production database.

## A. GitHub

1. Create a new empty private repository.
2. Upload the complete extracted `ZEVIX-Complete-TestBot` directory (keep both `bot/` and `creator/`).
3. Do not upload `.env`, databases, `.fernet` snapshots, keys or runtime files.

## B. Railway services

Create two services from the same GitHub repo.

### Service 1 — Bot

- Root Directory: `/bot`
- Builder: Dockerfile (auto-detect)
- Start command in Dockerfile: `python main.py`
- Volume mount: `/app/runtime_cache`
- Replicas: **1**
- Health check: monitor deploy logs and the bot's Owner health command; this is a long-polling worker, not an HTTP website.

Required variables:

| Variable | Value |
|---|---|
| `BOT_TOKEN` | New test BotFather token |
| `OWNER_ID` | Your numeric Telegram user ID |
| `STORAGE_CHAT_ID` | Numeric ID of a private test storage chat |
| `REQUIRED_CHANNEL_USERNAME` | `@your_test_membership_channel` |
| `VOTING_CHANNEL_ID` | Test channel ID/username; blank falls back to required channel |
| `DEFAULT_REVIEW_CHAT_ID` | Optional private test review group ID |
| `MODERATION_ALERT_CHAT_ID` | Optional private test moderation group ID |
| `MODERATION_LOG_CHAT_ID` | Optional private test audit channel; leave blank until created |
| `GROQ_API_KEY_1` | Optional Groq key for AI moderation; otherwise local filter/manual review |
| `GROQ_NAME_MODERATION_MODEL` | Optional; default `openai/gpt-oss-safeguard-20b`; currently preview-tier, confirm account access and pricing |
| `GROQ_IMAGE_MODERATION_MODEL` | Optional; default `qwen/qwen3.8-27b`. Confirm preview-model access and pricing before enabling photo moderation |
| `PAYMENTS_ENABLED` | `false` |
| `REQUIRE_ACTIVE_GIVEAWAY_RESTORE` | `true` only for production cutover; keep false for an empty test bot |
| `EXPECTED_ACTIVE_GIVEAWAY_COUNT` | Exact active-campaign count recorded from old Bot immediately before cutover; otherwise `-1` |
| `BACKUP_ENCRYPTION_KEY` | New test-only Fernet key; never copy a production key |
| `CREATOR_WEBAPP_URL` | Creator service public HTTPS origin |
| `CREATOR_API_URL` | Creator service private URL if supported, otherwise HTTPS origin |
| `CREATOR_EVENT_INGEST_KEY` | Same random secret as Creator `ZEVIX_EVENT_INGEST_KEY` |
| `CREATOR_OUTBOX_PATH` | `runtime_cache/creator_outbox.sqlite3` |

Other existing `.env.example` options can be added if required. `REQUIRED_CHANNEL_USERNAME` is intentionally a placeholder, not the old production channel.

### Generate test-only secrets locally

Generate **different** keys for the Bot backup and Creator bot-token encryption; the shared event-ingest key is a separate random string:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Copy the first Fernet value to Bot `BACKUP_ENCRYPTION_KEY`, the second to Creator `ZEVIX_BOT_TOKEN_ENCRYPTION_KEY`, and the random value to both event-ingest variables. Save the values privately; do not paste them into chat or commit them.


### Service 2 — Creator Mini App

- Root Directory: `/creator`
- Builder: Dockerfile (auto-detect)
- Public domain: generate HTTPS domain
- Volume mount: `/srv/zevix/data`

Required variables:

| Variable | Value |
|---|---|
| `ZEVIX_SYSTEM_BOT_TOKEN` | Same new test bot token as Bot service `BOT_TOKEN` |
| `ZEVIX_SYSTEM_BOT_USERNAME` | Test bot username without `@` |
| `ZEVIX_MASTER_OWNER_TG_ID` | Same numeric Owner ID |
| `ZEVIX_BOT_TOKEN_ENCRYPTION_KEY` | New Creator-only Fernet key |
| `ZEVIX_DATABASE_PATH` | `/srv/zevix/data/zevix.db` |
| `ZEVIX_EVENT_INGEST_KEY` | Same random value as Bot `CREATOR_EVENT_INGEST_KEY` |
| `ZEVIX_PUBLIC_BASE_URL` | Creator service public HTTPS origin |
| `ZEVIX_TRANSLATION_API_URL` | Optional private LibreTranslate-compatible endpoint |
| `ZEVIX_TRANSLATION_API_KEY` | Optional provider key |

`ZEVIX_SYSTEM_BOT_TOKEN` is used server-side to validate Telegram-signed WebApp launch data. It is never returned to browser JavaScript.

## C. Telegram setup

1. Create a NEW bot with @BotFather.
2. Add it as admin to your test membership channel, voting channel, storage chat and private review chat.
3. Give only the permissions it needs: read membership status, post/edit contestant cards, send review notifications.
4. In BotFather configure the Web App domain (`/setdomain`) to the Creator HTTPS host if the Telegram client requests it.
5. Start the bot once with your Owner account.
6. Open Creator Studio from the Bot home menu.
7. Create a test giveaway, select the voting channel and choose the desired Multi ON/OFF mode.
8. Submit a test participant, exercise manual review, then test channel Vote → Bot DM → Confirm vote.

## D. Critical deployment rules

- **Only one Bot service replica / one polling process per token.**
- Do not enable a webhook for the central ZEVIX system bot. The same token cannot be polled and receive webhook updates at the same time.
- Creator Bot Manager is for separate customer bot tokens only; server rejects the central token.
- Bot volume `/app/runtime_cache` is essential: its snapshot/outbox must survive redeploys.
- Creator volume `/srv/zevix/data` is essential: it stores Creator profile/projection/support state.
- Keep both volumes persistent. Do not attach a new empty volume over a populated deployment.
- Set all keys in Railway Variables only. Never commit them.
- Keep payments disabled while testing.

## E. What to test

1. `/start` membership gate.
2. Create new giveaway and choose Multi ON; same account votes for two contestants, but cannot vote twice for same contestant.
3. Create another giveaway and choose Multi OFF; same account can only cast one total vote.
4. Channel vote button opens the bot DM with the selected entry.
5. Non-member cannot vote; API timeout does not count a vote.
6. Pending entry shows Approve/Reject to authorized reviewers; shared alert does not expose pending name.
7. Duplicate/stale moderator taps do not make a second decision.
8. Bot process restart with volume retained restores existing records/scheduler.
9. Creator profile detects the Telegram user; another user's signed launch data cannot access Owner routes.
10. Creator service restart with volume retained preserves Creator records.
11. Stop Creator service temporarily and confirm Bot vote path still works; sync should retry later.

## F. Translation setup

English works without another service. Extra languages are enabled only after a private LibreTranslate-compatible provider is deployed and `ZEVIX_TRANSLATION_API_URL` is configured. Until then the language picker honestly lists English only.

## G. Do not cut over production from this test deployment

Do not paste production database files or keys into this test app. Production migration needs a separately reviewed backup/restore test, active campaign inventory, scheduler validation, one-poller cutover and owner approval. See `SAFE-CUTOVER-HINGLISH.md`.


## H. Final validation after first Railway deploy

Before inviting real users, verify the actual Bot service starts with PTB 22.8, receives `/start`, acknowledges callbacks, handles an expired membership lookup as retry (not a vote), and completes one campaign in each host-selected vote mode. Exercise Photo Review Approve/Reject separately from name review. Confirm the bot process has exactly one replica and persistent `/app/runtime_cache`; Creator must have persistent `/srv/zevix/data`. Check that pausing Creator does not block Bot voting and that the Bot outbox retries after Creator returns.

The local Bot suite used a temporary Telegram import shim; it is not a substitute for these live checks.


### Active campaign restore gate

For a production cutover, record the exact current active-giveaway count from the old Bot immediately before migration. Set `REQUIRE_ACTIVE_GIVEAWAY_RESTORE=true` and `EXPECTED_ACTIVE_GIVEAWAY_COUNT=<recorded count>`. Startup is blocked if no active giveaway restores or if the count differs. Do not guess this value. This count guard supplements (but does not replace) comparison of giveaway IDs, channel message IDs, participants, votes and end-times. Keep the guard disabled for an isolated empty test bot.
