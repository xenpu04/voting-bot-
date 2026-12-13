# Production Safety Notes — Read Before Any Future Migration

This package is for a new isolated test bot. It does not migrate or modify the running production bot.

## Never do these during testing

- Do not revoke the production BotFather token.
- Do not connect the production bot token to the test Creator Bot Manager.
- Do not set a webhook on the same token while the production bot is long-polling.
- Do not point the test bot at the production storage chat, review channel or production DB.
- Do not mount an empty volume over production runtime storage.
- Do not run two polling processes for the same bot token.
- Do not reset, delete, rename or "clean up" production campaign records.

## Why the same bot identity matters

Existing channel posts and callbacks belong to the Telegram bot and original message identifiers. A safe migration must preserve the bot identity/token, original storage state, channel IDs, message IDs, participant IDs, vote records, scheduler fields and campaign end timestamps. A new test bot cannot inherit these messages or callbacks.

## Required future migration rehearsal

1. Obtain and verify the actual current production source revision.
2. Create encrypted backup from the production Owner command and verify its upload result.
3. Retain the exact backup encryption key privately; never paste it into chat.
4. Restore a copy into an isolated staging environment, never onto production volumes.
5. Inventory each active giveaway: ID, state, channel ID, channel message ID, participants, approved/pending states, votes, end timestamp and scheduled tasks.
6. Verify existing channel buttons still resolve to the restored records and new voting follows the saved campaign mode.
7. Check scheduled endings and make sure no campaign is silently extended or ended early.
8. Perform a single-poller cutover only after the backup and restore checks succeed.
9. Keep the old backup and rollback instructions protected.

A short maintenance window may be needed to avoid lost interactions. Do not promise uninterrupted zero-downtime migration before the process and scheduler are tested. Telegram's Bot API cannot reconstruct historical database state just by reading arbitrary old storage-chat message IDs.


## Current test-release boundary

This package has no production DB, token or active campaign records. Do not connect it to the production bot token or mount the production storage volume in the test project. Production cutover remains a separate backup/restore and one-poller procedure after the new test bot passes real Telegram testing.


## Startup restore count guard

On the new Bot service, set `REQUIRE_ACTIVE_GIVEAWAY_RESTORE=true` and `EXPECTED_ACTIVE_GIVEAWAY_COUNT` to the exact active-campaign count recorded from the old Bot immediately before cutover. The new Bot refuses to poll if zero active campaigns restore or if the count differs. Do not guess this value. A matching count does not replace the required per-campaign, message-ID, vote and end-time checks above.
