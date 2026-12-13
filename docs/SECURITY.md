# Security and privacy requirements

- Store credentials only in environment variables; never commit `.env`, bot tokens, API keys, backup keys or production database files.
- Owner authorization uses numeric Telegram IDs, not usernames.
- Keep payments, wallet transfers, premium purchases and public bot connection disabled until requirements and abuse controls are reviewed.
- Public entry cards must not expose Telegram IDs by default.
- Shared moderator alerts should redact participant full names and personal identifiers unless an explicitly authorized role needs them.
- Main Owner private views may show sensitive review details; log access and decisions.
- Validate deep-link campaign/entry references against the database; never trust a link alone as proof of eligibility.
- Apply membership checks before counting votes.
- Do not treat unknown membership/API failure as confirmed non-membership or membership; ask the user to retry.
- Rate-limit sensitive actions, make decisions idempotent and audit admin actions.
- Backups must be encrypted and restore-tested.
- Do not include real participant data in tests or sample fixtures.
