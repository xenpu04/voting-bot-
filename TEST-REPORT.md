# Test Report — ZEVIX Complete Test-Bot Source

Date of the last recorded source release: 2026-12-01.

## Recorded test results

| Check | Result | Limitation |
|---|---:|---|
| Bot pytest suite | 224 passed | Temporary Telegram import compatibility shim; no live Telegram networking |
| Creator backend suite | 38 passed | FastAPI TestClient / local SQLite |
| Targeted Bot wizard, membership, privacy, dashboard and photo-review set | 34 passed | Temporary Telegram import shim |
| Creator frontend JavaScript syntax | Passed | `node --check` |
| Python AST syntax | 114 files passed | Bot and Creator source |
| ZIP CRC and secret/runtime scan | Passed | Test archives only |

## Covered Bot regressions

- Per-giveaway Multi ON/OFF uniqueness and duplicate protection.
- Channel Vote deep-link → Bot DM → membership gate → confirmation.
- Unknown membership/API timeout does not count a vote.
- Campaign wizard title/duration validation, vote-rule capture, cancel and timeout.
- Shared moderation alerts/cards mask names and full Telegram IDs; Main Owner private alerts retain details.
- Photo moderation uses separate `PHOTO_REVIEW` records and callbacks. Photo decisions do not modify participant-entry approval state; duplicate pending submissions are blocked.
- Groq image model default is configurable via `GROQ_IMAGE_MODERATION_MODEL`; no live Groq request was performed.

## Important limitation

The Bot suite was run with a temporary compatibility shim because `python-telegram-bot` was unavailable in the earlier execution environment. Passing these tests does not prove real PTB 22.8 startup, polling, callback delivery, rate limiting or permissions. Install `bot/requirements.txt` in Railway/a normal Python 3.12 environment and test with a separate BotFather test bot.

No real BotFather token, Telegram API, Railway project, production database, active giveaway or production scheduler was accessed.