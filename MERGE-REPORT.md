# Merge Audit — Uploaded ZEVIX Source Archives

This project was assembled from the six source archives re-uploaded in this conversation.

## Merge order

1. **`ZEVIX-Voting-Bot-VPS-Operations-Complete(2).zip`** — base Telegram bot source, operations, storage/recovery, tests and deployment assets.
2. **`ZEVIX-Voting-Details-Fix-Patch(2).zip`** — applied its relevant source/test overlay on top of the base Bot. The nested duplicate Bot ZIP was not copied as an additional directory.
3. **`ZEVIX-Name-Moderation-Groq-Safeguard-Upgrade(2).zip`** — applied Groq name moderation and related service/handler/test changes.
4. **`ZEVIX-Moderation-Final-Fixes-Patch(2).zip`** — applied manual moderation fixes and regression tests after the name moderation update.
5. **`ZEVIX-Test-Suite-Alignment-Patch(2).zip`** — applied test alignment and additional security/handler test coverage.
6. **`ZEVIX-Creator-Platform-MVP(2).zip`** — included the Creator Platform backend, original static app, and Creator tests; then updated its UI to remove fabricated sample/demo records and added the Creator integration endpoints and no-vote UI flow.

## Additional integration work in the merged source

- Campaign-level Multi voting ON/OFF selection for each newly-created giveaway.
- Channel Vote buttons use bot deep-links. The Bot DM asks for confirmation, checks required membership, and only then commits the vote.
- Membership API unknown/unavailable is not treated as non-membership and does not count a vote.
- Bot remains authoritative for giveaway and vote records; a durable SQLite outbox syncs committed data to the Creator projection asynchronously.
- Participant moderation states and names are safely projected; pending/rejected names are masked.
- Approved participant vote totals and final winner/not-winner outcomes are projected to Creator.
- Creator duplicate event/vote ingestion is idempotent and returns current totals; duplicate profile refresh does not inflate vote count.
- Central System Bot token is rejected by the Creator Bot Manager to prevent polling/webhook conflict.
- Creator Mini App uses invisible signed Telegram WebApp launch-data verification for profile detection; no email/password/login form exists.
- Mini App has no vote submission UI; it shows real Bot-synced data only.
- Optional language picker uses configured LibreTranslate-compatible provider; it truthfully falls back to English-only when no provider exists.
- PTB AIORateLimiter configured for 25 global requests/second and up to three RetryAfter retries; dependency extra is included.
- Separate Dockerfiles are provided for `/bot` and `/creator` Railway root directories.

## Excluded from the merged project

- `.env` files, actual tokens, real Groq keys, production Telegram IDs, runtime DBs, encrypted backups, private backup-key file, logs, compiled bytecode and test caches.
- No production database or active giveaway records were copied.


## Second verification and remaining source fixes (2026-12-01)

- Updated `VoteService` documentation to match the actual host-selected per-giveaway rule: Multi ON is one vote per contestant/account; Multi OFF is one total vote/account. Legacy campaigns without the field retain the old ON behaviour.
- Added a separate atomic `PHOTO_REVIEW` record and dedicated photo Approve/Reject callbacks. These decisions update only `photo_status`, never the participant's giveaway-entry approval status.
- Photo-review cards sent to shared chats show only a masked account reference; Main Owner receives the full name/Telegram ID privately. Duplicate pending photo submissions are blocked.
- Fixed zero-padded masked account suffix in host review cards.
- Added regression coverage for photo approval/rejection, unauthorized actions, identity redaction and duplicate pending photo submissions.

- Updated Groq image moderation from retired `qwen/qwen3.6-27b` to configurable `GROQ_IMAGE_MODERATION_MODEL` (default `qwen/qwen3.8-27b`); the previous model was shut down on 2026-09-14.
- Added a regression assertion for the configured vision model.

## Latest tests

- Bot pytest: **224 passed** using a temporary local Telegram import shim because the real PTB package was unavailable here.
- Creator pytest: **38 passed**.
- Targeted Bot review/wizard/membership/privacy/photo tests: **34 passed**.
- JavaScript syntax, Python AST syntax parsing and ZIP integrity checks are run as part of release verification.

No real Telegram token, Telegram API, Railway project or production storage was accessed.

Groq lists Qwen 3.8 27B and GPT-OSS-Safeguard 20B in its preview-model catalog. Qwen 3.8 is the current successor to Qwen 3.6 but should be treated as preview-tier, not as a guarantee of production availability. Both image and name moderation fail safe to UNCERTAIN/manual review on provider errors.
