# Storage and migrations

The final database schema must be chosen after reviewing the existing source and database format, to preserve compatibility.

Expected entities include users, channels, campaigns, entries, votes, membership requirements, moderation cases, audit events, reward ledger, promo codes and an outbox. This is a planning list, not an active schema.

Never use an in-memory dictionary as the authoritative store for votes or campaigns. Do not reset a production database during an upgrade.
