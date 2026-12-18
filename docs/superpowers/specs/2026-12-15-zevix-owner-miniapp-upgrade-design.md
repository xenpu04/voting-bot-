# ZEVIX Owner Controls and Mini App Upgrade — Design

## Intent
Upgrade the existing ZEVIX Creator Mini App and Telegram owner panel into a coherent, trustworthy control experience. Owners need a single place to find a user, grant/revoke Premium, suspend/restore bot access, inspect moderation operations, and review auditable actions. Participants need real voting activity and rank-gap information from the bot's accepted vote records, not estimated UI counters.

## Goals
- Keep the existing Python Telegram bot, FastAPI Creator API, SQLite projection database, and durable bot-to-Creator outbox.
- Consolidate duplicate Owner Panel shortcuts into a small set of clear sections.
- Add owner-only user lookup, Premium grant/revoke, and explicit bot-wide suspend/restore controls.
- Show participants their current vote rank and exact vote gap to first, second, and third place, based only on synced vote records and only while standings are visible/available.
- Add real My Votes history, persistent Inbox notifications, and saved Dusk/Light/Dark/Auto appearance preferences.
- Replace the dense dark/plum Creator Studio styling with a consistent responsive, mobile-first ZEVIX Mini App system and five-item bottom navigation.
- Improve name moderation fairness for ordinary names and ensure uncertain cases remain pending, never auto-approved.
- Prevent the bot's outbound content guard from failing open when its rules fail.

## Non-goals and safety boundaries
- A display-name moderation result must never ban or restrict a Telegram account. Only an explicit owner action can create a bot-wide ban.
- Creator Mini App account suspension and Telegram bot-wide ban are distinct controls; the UI must label them accurately.
- The bot's Telegram-backed giveaway store remains authoritative. Mini App create action opens the existing seven-step bot wizard; it must not claim an independent draft/listing was published as a live bot giveaway.
- Do not reveal voter identities for anonymous votes or names that have not passed moderation.
- No changes to payment enablement or payment provider setup.
- Channel verification remains server-side and based on real Bot API observations.

## Existing architecture findings
- Creator API is FastAPI + SQLite (creator/app/main.py) and authenticates each request against Telegram-signed initData.
- Bot data is projected asynchronously through bot/services/creator_sync.py; vote ingestion is event-idempotent.
- Giveaway wizard and vote policy are bot-owned (bot/handlers/giveaway_wizard.py, bot/services/vote_service.py).
- Creator has profile, campaign, activity, channels, support, premium grant, and audit views; it lacks actual My Votes, persistent Inbox, complete owner user controls, and participant rank-gap data.
- Persistent bot-ban service exists but is not wired into startup/owner commands. It currently needs an owner-only explicit ban path and unban support.
- Current frontend has duplicated CSS overrides and legacy Creator Studio navigation, so a focused design-system/layout pass is needed rather than layering more one-off styles.

## Approaches
1. Rewrite the stack / replace the bot database. Rejected: risks existing giveaways, vote rules, Telegram storage recovery, and Railway deployment compatibility.
2. Build Mini App-only synthetic giveaway publishing. Rejected: current Mini App does not own the bot's authoritative giveaway storage; this could claim success without creating a real bot campaign.
3. Extend current architecture with clear source-of-truth boundaries. Selected: bot remains authoritative for giveaways, votes, moderation and bot bans; Creator API stores safe projections, user preferences and inbox events; Telegram-signed initData remains the identity boundary. This avoids duplicate state and protects current campaigns.

## Product behavior
### Owner controls
- One Owner Panel entry per domain: Users & Premium, Moderation, Operations, and Audit.
- User lookup uses numeric Telegram ID or username/Creator ID; no broad public directory.
- Premium grant extends from the later of now/current expiry; revoke ends access immediately.
- Bot ban/suspend is an explicit owner action with reason, persistent across restart, and unban restores access. The main Owner ID is exempt.
- Each privileged change is audit logged. Granted bot admins cannot ban/unban users or grant/revoke Premium unless separately authorized as the main Owner.

### Voting standings and My Votes
- For each user's own entry, calculate vote count and competition rank from current projected vote rows.
- Show votes needed to tie/overtake ranks 1, 2, and 3; ties are displayed as ties, not falsely assigned unique places.
- Respect configured winner count when labeling prize places. Never fabricate values; return unavailable when no approved entries or no current votes exist.
- My Votes lists the signed-in user as voter, chosen contestant, giveaway title, timestamp, and current status. Anonymous/hidden identity rules remain unchanged.

### Inbox and settings
- Persist notifications in SQLite, support read / mark all read, and link notifications to the related giveaway where available.
- Store user's appearance preference in the Creator record; Auto follows Telegram theme updates, while Dusk/Light/Dark are explicit app themes.
- Five bottom destinations: Home, Giveaways, central Create action, Inbox, Settings. On desktop, retain a compact sidebar as a complementary navigation.

### Moderation and outbound text
- Benign personal names and single generic words must not be treated as evidence of illegal intent. Ambiguous matching remains human review.
- Account bans are not a moderation outcome.
- Outgoing text safety must fail closed to a neutral notice on filter errors, while storage records remain byte-exact and exempt.

## Remaining builder calls
- Keep the existing SQLite migrations additive and backward compatible.
- Use current Creator UI (vanilla JS/CSS) and existing test suite; no new frontend dependency.
- Use the Bot's existing seven-step wizard for real giveaway creation, launched from the Mini App using the configured bot deep link.
- Deploy through Railway only after CI and review; do not alter the live main branch automatically.
