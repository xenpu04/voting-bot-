# Voting Bot — Starter Foundation

This repository is the initial, source-controlled foundation for a Telegram voting / giveaway bot and its optional Creator Mini App.

> **Starter stage:** this is not the complete production bot yet. The first screenshots have been converted into requirements and an extensible project layout. More screenshots and existing source files will be reviewed before feature modules are implemented or merged.

## What is visible in the supplied reference screenshots

- Telegram start screen with a structured menu: Giveaways, Premium/Plans, Profile, Channels, Connect, referral/rewards, missions, promo codes, history, wallet, support/request, official channel and owner information.
- A second bot layout with an **Open Mini App** button and Events, Plans, Profile, Channels and Features.
- Registration flow: `/start`, registration confirmation, profile-sharing message and already-participated response.
- Giveaway creation begins by asking for a public channel username or private numeric chat ID, with a Cancel action.
- Public giveaway channel cards show campaign branding, contestant display name, optional participant reference, reactions/statistics and a Vote button.
- A pinned campaign message can communicate prize and voting rules.

These are observations from screenshots, not assumptions that every feature is already implemented.

## Project principles

1. **One source of truth:** campaign state, entries and votes belong to the bot database. The Mini App is a connected interface, not a second voting engine.
2. **Vote in the bot:** channel Vote button opens the bot with a validated deep-link context; the user confirms in the bot chat. The Mini App does not submit votes.
3. **Host-controlled mode:** single-vote or multi-choice rule is selected per giveaway by its host and stored with that giveaway. Participants cannot switch it.
4. **Membership before vote:** a confirmed non-member is asked to join; an API timeout/unknown result is never treated as confirmed non-membership.
5. **No silent state changes:** published giveaway rules are immutable unless an explicit, audited owner action changes them.
6. **Privacy first:** public entry cards use a public display name/reference. Full Telegram IDs and private profile fields are owner-only unless the host explicitly enables a reviewed public field.
7. **Idempotency:** repeated callback taps and retried API events must not create duplicate votes, entries, channel posts or rewards.
8. **Honest feature flags:** payment, wallet, premium purchase, connect, referral rewards and similar modules stay disabled until their rules, safeguards and screenshots are reviewed.
9. **Preserve live data:** migrations must be backwards-compatible and tested against a copy before any production cutover.

## Initial repository layout

See the folder structure in the repository. The Bot is the primary application; Creator Mini App/API implementation follows after the remaining screenshots are reviewed.

## Local setup

1. Use Python 3.11 or newer.
2. Create a virtual environment and install `requirements.txt`.
3. Copy `.env.example` to `.env` and set a **test bot** token.
4. Run `python main.py`.
5. Run `pytest` for the starter tests.

Do not put bot tokens, database backups, encryption keys or personal credentials in GitHub.

## Deployment target

Railway is the initial test host. A persistent volume is required for the SQLite database and backups. Keep one polling replica for a bot token. Do not run the same token in both polling and webhook modes.

## Next work

The next screenshots should cover each menu item and every step of the creation / review / voting flow. Feature implementation will be based on those references, followed by the user's original source files.

- [Feature catalogue](docs/FEATURE-CATALOG.md)
- [Observed user flows](docs/USER-FLOWS.md)
- [Architecture decisions](docs/ARCHITECTURE.md)
- [Privacy and anti-abuse](docs/SECURITY.md)
- [Test plan](docs/TEST-PLAN.md)