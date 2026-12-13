# Production Safety Notes — Read Before Any Future Migration

This repository is for an isolated test bot. It does not migrate or modify the running production bot.

## Never do these during testing

- Do not revoke the production BotFather token.
- Do not connect the production bot token to the test Creator Bot Manager.
- Do not set a webhook on a token while the production bot is long-polling.
- Do not point the test bot at production storage/review channels or production database.
- Do not mount an empty volume over production runtime storage.
- Do not run two polling processes for the same bot token.
- Do not reset/delete production campaign records.

## Why identity and records matter

Existing channel posts and callbacks belong to the Telegram bot and original message identifiers. A safe migration must preserve bot identity/token, storage state, channel IDs, message IDs, participant IDs, votes, scheduler fields and campaign end timestamps. A new test bot cannot inherit those messages or callbacks.

## Required migration rehearsal

1. Verify the actual production source revision.
2. Create an encrypted backup from the production Owner command and confirm the storage upload succeeded.
3. Retain the exact backup encryption key privately; never paste it into chat.
4. Restore a copy into isolated staging, never production volumes.
5. Inventory every active giveaway: ID, status, channel/message IDs, participants, review states, votes, end timestamp and scheduled work.
6. Verify old channel buttons still resolve to restored records and host-selected voting rules.
7. Verify scheduler recovery does not silently extend or prematurely end campaigns.
8. Perform a one-poller cutover only after backup/restore checks succeed.
9. Keep rollback instructions and the old encrypted backup protected.

A short maintenance window may be needed. Do not promise zero downtime before verifying scheduler and interaction recovery. Telegram Bot API cannot reconstruct the original database just by reading old posts.

## Test-release boundary

No production token, DB or active giveaway records are included. Do not connect this package to production credentials or storage. Production cutover remains a separate backup/restore and one-poller procedure after the test bot passes live Telegram tests.