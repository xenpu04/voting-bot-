# Architecture decisions

- Telegram Bot is the authoritative writer for giveaway, entry, membership and vote data.
- Mini App is a client/view layer; it must not become a second vote engine.
- A channel Vote button should open the Bot with campaign/entry context; confirmation occurs in the Bot chat.
- Callback queries should be acknowledged promptly before slow network/database operations.
- Votes must be idempotent and constrained by a database uniqueness rule matching each campaign's voting mode.
- Voting mode is stored per campaign and is immutable after publication unless a privileged audited operation explicitly changes it.
- Membership verification has three outcomes: member, confirmed non-member, unknown/API failure. Unknown must never be treated as confirmed non-member.
- One bot token runs one update consumer. Do not run polling and webhook simultaneously.
- Use a persistent Railway volume for database and backups.
- Use migrations; never reset production data during upgrades.
- Use a durable outbox for non-critical Bot-to-Mini-App events so API outages cannot block vote acceptance.
- Start with a modular monolith; split services only when deployment needs are established.
