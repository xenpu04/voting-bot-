# ZEVIX Owner Controls and Mini App Upgrade Implementation Plan

> **For agentic workers:** Implement task-by-task and verify each task before moving on.

**Goal:** Deliver reliable Owner user controls, participant rank-gap insights, real My Votes/Inbox/theme behavior, and a polished Telegram-first Mini App without duplicating the bot's authoritative giveaway state.

**Architecture:** Keep the Telegram bot as the source of truth for giveaways, votes, moderation and bot-wide bans. Extend the existing FastAPI/SQLite Creator projection and its authenticated APIs for read views, notifications, preferences and Master Owner operations. Redesign the current vanilla HTML/CSS/JS frontend rather than introducing a new framework.

**Tech Stack:** Python 3.12, FastAPI, Pydantic, SQLite, python-telegram-bot, vanilla JavaScript, CSS, GitHub Actions.

**Spec:** docs/superpowers/specs/2026-12-15-zevix-owner-miniapp-upgrade-design.md

## Global Constraints
- Preserve the current bot, Creator, Telegram storage, outbox and Railway deployment architecture.
- Never use user-submitted display names as grounds for account-wide bans.
- Owner-only actions require Telegram-signed initData and the configured Master Owner ID (bot-side ban controls require CONFIG.owner_id).
- Bot-wide user bans persist across restart; main Owner ID is exempt.
- The bot's giveaway store remains authoritative; Mini App Create launches the bot's actual guided wizard.
- Anonymous and moderation-hidden voter identities remain hidden.
- Additive SQLite migrations only; no destructive data reset.
- Payment configuration remains unchanged.

## Review Focus
- Tied standings and equal vote counts must not produce false rank gaps; test ties and zero-vote cases.
- Multi-vote campaigns must count the synced vote events once each and reject duplicate event IDs; test duplicate ingest.
- Suspension/ban must not lock out the configured Owner; test owner exemption and user recovery.
- Non-owner initData, forged headers, and granted Bot Admin roles must not gain Master Owner actions; test every new route and bot command permission.
- Moderation provider outage or filter exception must not approve ambiguous entries or pass unsafe outbound text; test fail-closed behavior without banning accounts.

### Task 1: Bot owner user controls and persistent bans
**Files:**
- Modify: bot/services/user_ban_service.py
- Modify: bot/handlers/owner.py
- Modify: bot/utils/keyboards.py
- Modify: bot/main.py
- Create/Modify tests: bot/tests/test_user_bans.py, bot/tests/test_owner_user_controls.py

- [ ] Add failing tests for ban persistence, unban, owner exemption, private-chat-only execution, and main-owner-only permission.
- [ ] Run targeted tests to confirm they fail for missing behavior.
- [ ] Implement unban_user(telegram_id, actor_id, reason_code) with persisted status transition and audit event.
- [ ] Wire PersistentUserBanService into startup and a global handler guard before normal handlers.
- [ ] Add owner-only /admin user, /admin ban, and /admin unban commands; show a compact Users & Premium panel and consolidate duplicate Owner Panel shortcuts.
- [ ] Run cd bot && python -m pytest -q and compileall.

### Task 2: Creator schema and authenticated owner APIs
**Files:**
- Modify: creator/app/main.py
- Modify: creator/tests/test_premium_access.py
- Modify: creator/tests/test_security.py

- [ ] Add regression tests for Premium revoke, owner user search, access suspend/restore, owner exemption, and non-owner denial.
- [ ] Add additive columns/tables for appearance preference, access suspension, and persisted notifications.
- [ ] Add Master Owner user lookup/search and Premium revoke endpoints; audit every mutation.
- [ ] Add separate Creator Mini App suspension/restore endpoints. These must never claim to ban the Telegram bot account.
- [ ] Extend overview with genuine hosted/joined/vote counts.
- [ ] Add authenticated My Votes and Inbox APIs, with read/mark-all-read behavior.
- [ ] Add participant standings fields: rank, tie state, winner-slot count, and vote gaps to first/second/third; derive from current database vote rows.
- [ ] Add notification creation for new incoming votes, winner-result changes and Premium changes.
- [ ] Run Creator tests and compileall.

### Task 3: Sync contracts and moderation safeguards
**Files:**
- Modify: bot/services/creator_sync.py
- Modify: creator/app/main.py (sync models and ingest handlers)
- Modify: bot/services/moderation_pipeline.py only if regression tests identify a fairness issue
- Modify: bot/services/outgoing_content_filter.py
- Modify: bot/tests/test_filter.py, bot/tests/test_outgoing_content_filter.py, bot/tests/test_moderation.py

- [ ] Add tests for max-winner metadata and vote projection consistency.
- [ ] Extend the campaign sync payload with the authoritative configured winner count.
- [ ] Keep single ambiguous-word matches review-only; ensure common personal names are not account-banned.
- [ ] Make outbound sanitizer return a neutral block notice if a configured filter unexpectedly errors; continue exempting internal storage records.
- [ ] Test safe neutral text, high-confidence disallowed trade promotion, storage-record exemption and filter exceptions.

### Task 4: Telegram-first Mini App frontend
**Files:**
- Modify: creator/app/static/index.html
- Modify: creator/app/static/style.css
- Modify: creator/app/static/app.js

- [ ] Add frontend behavior tests or static contract checks for five-tab navigation and API-driven screens.
- [ ] Replace stacked style overrides with a consistent Dusk token system plus Light, Dark and Auto variants.
- [ ] Add mobile bottom navigation: Home, Giveaways, Create, Inbox, Settings; retain responsive desktop navigation.
- [ ] Create a concise dashboard with live backend stats, recent campaigns, and clear shortcuts.
- [ ] Build Giveaways Hosting/Participating tabs, Active/Past filters and real search.
- [ ] Rename/shape participant history as My Entries and add a real My Votes screen from the authenticated vote-history API.
- [ ] Show exact standings and vote gaps for 1st/2nd/3rd from server-returned figures.
- [ ] Add persistent Inbox with read status and navigation.
- [ ] Add Settings with real profile, theme selector, channels/help/about links and preference persistence.
- [ ] Make Create open the real bot seven-step wizard using Telegram deep links; do not simulate Mini App publication.
- [ ] Ensure Telegram ready/expand/safe-area, BackButton, haptics and theme events remain functional.
- [ ] Run node --check creator/app/static/app.js.

### Task 5: Owner Console UI, verification and release proposal
**Files:**
- Modify: creator/app/static/index.html
- Modify: creator/app/static/style.css
- Modify: creator/app/static/app.js
- Modify tests as needed.

- [ ] Consolidate Owner Console into Users & Premium, Moderation, Support/Operations and Audit sections.
- [ ] Add searchable Creator accounts with Premium state, Premium grant/revoke, and clearly labeled Creator-console suspension/restore.
- [ ] Expose bot-ban controls only in the Telegram main-owner panel where the persistent bot ban guard is authoritative.
- [ ] Keep moderation queue actions in the bot review workflow; Mini App must not invent unavailable approval controls.
- [ ] Run full CI suite, frontend syntax check, Python compile checks, and Docker builds.
- [ ] Open a pull request, inspect CI and diff, and leave deployment/merge to explicit Owner approval.
