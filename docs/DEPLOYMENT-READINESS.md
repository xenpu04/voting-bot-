# Deployment readiness and release gates

## Verified in GitHub on the merged main branch

- Canonical Bot + Creator archive manifest: 152/152 files matched their recorded SHA-256 and size before deployment-hardening edits.
- Complete repository tree on `main`: 190 files — Bot 131, Creator 20, VPS Manager 25, plus root docs/workflows/config.
- GitHub Actions on merged commit `b735b4540418a4180e7cb03edc617c769f8d4173`: all 6 jobs passed.
- Telegram Bot pytest suite: **224 passed** using the declared Python Telegram Bot 22.8 dependency.
- Creator API / Mini App suite: **38 passed**.
- VPS Manager suite: **36 passed**.
- Python compile checks across Bot, Creator and VPS Manager: passed.
- Creator frontend JavaScript syntax: passed.
- Bot and Creator Docker image builds: passed.
- Uploaded archive ZIP CRC checks: passed.
- Real `.env` files, Telegram/Groq tokens, backup encryption key, private keys, runtime databases and backups were excluded from Git.

## Not yet verified on live infrastructure

- Telegram Bot API startup, a real BotFather test token, membership/channel permissions and the configured Mini App domain.
- Groq account entitlement, rate limits and currently enabled moderation model IDs. With no configured Groq key, uncertain content must continue through the Bot's manual-review fallback.
- Railway service setup, environment variables, persistent volumes and public HTTPS domains. No Railway project is currently configured in the connected account.
- VPS Manager installation on the target VPS, stable tunnel/domain and Google OAuth login. Its owner-managed control-plane remains a separate application.
- Production database restore, active campaign continuity, scheduler behavior and any production cutover.

The successful CI run verifies code, tests and container builds; it does not simulate a live Telegram session or prove that provider credentials and external services are configured.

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

The source is merged to `main` and all CI jobs are green. Do not switch a real audience or production database to this release until live test-token flows pass, persistent volumes survive restarts, encrypted backup/restore is demonstrated, Groq model access is confirmed (or fallback-to-review is accepted), and an owner-approved migration/rollback plan exists.

The VPS Manager is a separate owner control-plane foundation, not a public customer-hosting platform. Its own `vps-manager/PRODUCTION_RELEASE_CHECKLIST.md` remains authoritative for that app and lists compute isolation, MFA, cloud/provider integration, external key management, off-site backups and other release gates that are still incomplete.
