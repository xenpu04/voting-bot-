# Bot services

Business logic should live in services, not directly in Telegram handlers.

Planned modules:
- `registration_service`: Telegram identity and participation uniqueness.
- `channel_service`: public/private target resolution and bot permission checks.
- `giveaway_service`: campaign lifecycle, schedule and publication.
- `membership_service`: member/non-member/unknown tri-state verification.
- `voting_service`: campaign-specific voting rules and idempotency.
- `moderation_service`: text/image moderation and manual review.
- `results_service`: campaign closing, ranking and winner workflow.
- `audit_service`: Owner/moderator decisions and sensitive access history.

These are planned modules, not implemented features. Add implementations after the complete screenshots and existing source are reviewed.
