# Test plan

## Core Bot
- `/start` and menu rendering.
- Registration idempotency and repeated `/start`.
- Owner-only command access.
- Giveaway wizard cancellation and invalid channel ID handling.
- Public/private channel permission checks.
- Campaign end-time validation and scheduler recovery.
- Vote callback acknowledgement and stale callback handling.
- Membership member/non-member/unknown outcomes.
- Single and multi voting uniqueness constraints.
- Concurrent double-click and retried callback idempotency.
- Moderation approve/reject permissions and duplicate decisions.
- Privacy redaction in public posts and shared admin alerts.
- Backup encryption, restore and schema migration.

## Mini App
- Automatic Telegram profile context inside Telegram.
- Reject invalid/expired signed launch data server-side.
- Owner dashboard authorization.
- Do not allow vote submission from Mini App.
- Empty database shows truthful empty states, not fake metrics.
- Read-only data sync and offline/retry states.

## Release
- Use a separate BotFather test bot and test channels.
- Run one polling replica per token.
- Confirm persistent volume survives restart.
- Verify active campaigns and message IDs on a database copy before production migration.
