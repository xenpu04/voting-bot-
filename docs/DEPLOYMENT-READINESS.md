# Deployment readiness and release gates

## Verified from source

- Canonical Bot + Creator source archive manifest: 152/152 files matched their recorded SHA-256 and size before deployment-hardening edits.
- Creator automated tests: 38 passed locally.
- VPS Manager automated tests: 36 passed locally.
- Python compilation across Bot, Creator and VPS Manager: passed.
- Creator frontend JavaScript syntax: passed.
- ZIP CRC checks for all re-uploaded archives: passed.

## Not verified in this sandbox

- Full Bot pytest suite: the local runtime does not have `python-telegram-bot`; package installation could not reach the package index because DNS was unavailable. CI installs the pinned Bot dependencies and must pass before merge.
- Docker image builds: Docker daemon is not available in this sandbox; GitHub CI builds the Bot and Creator images.
- Live Telegram Bot API, Groq model entitlement/limits, Telegram channel permissions and actual BotFather Web App domain.
- Railway project variables, volumes and public HTTPS domain.
- VPS Manager Google OAuth configuration, stable tunnel/domain and live target VPS runtime.
- Production database restore, active campaigns, scheduler continuity and any production cutover.

## Required test deployment sequence

1. Create a fresh BotFather test bot and a private test membership/voting channel. Do not use the production token.
2. Configure Bot variables from `bot/.env.example`, keeping `PAYMENTS_ENABLED=false`.
3. Deploy Creator separately with a persistent `/srv/zevix/data` volume and `/api/health` health check.
4. Deploy one Bot replica with a persistent `/app/runtime_cache` volume. Never run two polling processes with one token.
5. Set a random shared event-ingest key on Bot and Creator. Use separate fresh Fernet keys for backup encryption and Creator token encryption.
6. Verify `/start`, membership success/non-member/unknown behavior, giveaway wizard, manual review, channel Vote deep link, Bot DM confirmation, single/multi vote uniqueness and restart recovery.
7. Pause Creator and verify Bot vote acceptance still works while outbox sync retries. Restore Creator and confirm the projection catches up.
8. Run a copy-only backup and restore drill against disposable data before any production data migration.

## Production gate

Do not merge/deploy as a production bot until all GitHub CI jobs are green, test-token flows are verified against Telegram, persistent volumes survive restarts, encrypted backup/restore is demonstrated, Groq model access is confirmed or fallback-to-review is accepted, and an owner-approved migration/rollback plan exists. The VPS Manager is a separate owner control-plane foundation, not a public customer hosting platform; its own `vps-manager/PRODUCTION_RELEASE_CHECKLIST.md` remains authoritative for that app.
