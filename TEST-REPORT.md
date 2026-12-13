# Test Report — ZEVIX Complete Test-Bot Source

Date: 2026-12-01

## Fresh local checks

| Check | Result | Environment / limitation |
|---|---:|---|
| Full Bot pytest suite | **224 passed** | Temporary minimal Telegram import compatibility shim; no real Telegram networking |
| Creator backend tests | **38 passed** | FastAPI TestClient / local SQLite |
| Bot targeted wizard, membership, moderation privacy, host dashboard and photo-review tests | **34 passed** | Temporary Telegram import shim |
| Creator frontend JavaScript (`node --check`) | Passed | Static syntax check |
| Python AST syntax parse | **114 files passed** | Bot and Creator application source |
| ZIP `testzip()` CRC validation | Passed | Both full and compact archives |
| Archive secret/runtime scan | Passed | Excludes env/secrets, DBs, snapshots, logs, caches, compiled files |

## Bot-specific new regression coverage

- Per-giveaway Multi ON/OFF mode and atomic duplicate protection.
- Channel Vote deep-link opens Bot DM; membership gate and confirmation flow.
- Membership check unknown/timeout is not treated as confirmed non-membership.
- Campaign wizard requires title and bounded duration, captures host vote rule, supports cancel and timeout.
- Shared moderation alerts and review/dashboard cards mask names and full Telegram IDs; Main Owner private alerts contain full detail.
- Photo moderation has independent `PHOTO_REVIEW` records and dedicated Approve/Reject callbacks. Photo decisions do not change participant entry status; shared cards redact identity; duplicate pending photo submissions are blocked.
- The configured image model defaults to `qwen/qwen3.8-27b`; the older `qwen/qwen3.6-27b` was retired. A test asserts the configured default; no live Groq API request was made.

## Important interpretation

The full Bot suite was run with a temporary compatibility shim for `telegram` imports because `python-telegram-bot` is not installed in this execution environment. A package installation attempt could not reach PyPI due DNS/network restrictions. Therefore, **224 passing Bot tests do not prove the real PTB 22.8 handler/runtime/network stack**. Install `bot/requirements.txt` in Railway/a normal Python 3.12 environment and verify application startup, polling, callbacks, rate limiter and channel permissions with a separate test bot.

No real BotFather token was used. No live Telegram API calls were made. No Railway deployment was created. No production database, token, active giveaway, channel post or scheduler was accessed or modified.
