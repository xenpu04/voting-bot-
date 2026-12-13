# ZEVIX Creator update

- Added a Telegram-derived profile screen with avatar, display name, username, Telegram ID, Creator ID, membership tier and Premium expiry.
- Added account/session information and Telegram-only sign-in messaging. No email/password login was added.
- Hid the My Bot navigation item from Free accounts. It appears only when the Creator ID has an active Premium entitlement.
- Added a server-side Premium dependency to bot details, bot connection/replacement and campaign publishing routes. Free accounts receive HTTP 403 even if they call these APIs directly.
- Expanded the Premium catalogue to 16 feature areas and added corresponding locked module switches.
- Premium module controls unlock only after the backend reports an active entitlement.
- Added tests for Telegram profile details, profile photo storage, Free-account bot access denial, campaign/module access denial and active-Premium bot access.

Existing production bots are not modified by this project update.

## 2026-11-20 — Private vote history and faster profile experience

- Added personal participation summary: total giveaways entered, wins, not-won results and total votes received.
- Added a Profile-only participation history. Each campaign opens a scoped vote details view for the signed-in participant.
- Added compact voter rows with circular profile photo/initial avatar on the left, name in the middle and Telegram ID on the right.
- Added private backend endpoints for a user's own participation list and campaign-specific vote details; users cannot inspect another user's participation record.
- Added trusted worker event ingestion for participant and vote records, protected by `ZEVIX_EVENT_INGEST_KEY`.
- Anonymous votes remain aggregate-only. Non-voter identities are not exposed; only a count is shown when the worker supplies a reliable eligible-voter count.
- Added indexes, SQLite WAL/busy timeout, bounded pagination, request timeouts, a short public discovery cache, lazy photo loading and graceful loading/error states.
- Added tests for named voters, anonymous-vote privacy, non-participant denial and ingestion-key enforcement.

## Latest update — Free result access, translation and Telegram slash commands

- Kept basic winner reports, winner names and vote totals available to Free and Premium accounts; Premium no longer gates result visibility.
- Public result reports are shown only for campaigns explicitly opted into Discovery and never expose full Telegram user IDs.
- Reduced Premium catalogue to practical giveaway operations: multi-channel management, scheduling, custom eligibility/channel checks, duplicate-entry protection, participant export, campaign/result cards, closing reminders, moderator roles and review/disqualification queue.
- Added a language selector with Telegram/browser auto-detection. Additional target languages are loaded from the configured LibreTranslate-compatible provider; user-generated names, giveaway titles and IDs are excluded from translation payloads.
- Registered public commands for private chats and groups, and owner-only management commands in the connected owner's private chat via Telegram `setMyCommands`.
- Added `/commands` and a command reference panel in Bot Management. `/help` also lists owner tools when the connected owner opens the bot in private chat.
- Bot command processing requires a public HTTPS webhook configured by `ZEVIX_PUBLIC_BASE_URL`; command suggestions can be set without it, but updates cannot reach the app until the webhook is configured.
- Added regression checks for group/private command scopes and `/commands` handling.


## Numeric ID and single Home update

- Removed ZEVIX login sessions, bearer tokens, logout UI/API, and the legacy sessions database table.
- Protected endpoints now verify Telegram signed `initData` per request and resolve the profile by numeric Telegram ID.
- Removed Guest Explorer and Recovery Center navigation/section.
- Merged Creator Overview cards and workspace status into the single Home page; Creator Overview links now route to Home.
- Replaced Creator Identity Protected sign-in messaging with Numeric Telegram ID detection messaging.
- Added a no-key MyMemory fallback to automatic translation; Telegram language is preferred over browser language.


## Latest identity and navigation correction
- Removed the stale ZEVIX logout click handler that referenced a deleted UI element and could interrupt app initialization.
- Kept identity resolution tied to Telegram's signed numeric user ID on each request; no ZEVIX session, password, email login, or logout flow is created.
- `/start` on a connected bot now upserts the Telegram user profile by numeric ID and opens the Mini App with a Telegram Web App button in private chats.
- Removed the manual user-recovery/migration panel and replaced it with automatic Telegram-ID profile/data continuity information.
- Kept Creator Overview embedded in the single Home page and wired Home overview counters to live Creator Overview API values.
- Repaired Auto language initialization, added dynamic language-list loading, Hindi local labels, deduped translation batches, text-node translation for dynamically added content, and translation busy-state handling.


## Latest translation and voter-privacy correction
- Removed the outdated MyMemory fallback references. Multilingual translation now requires the bundled or separately configured LibreTranslate service; the app never claims unsupported languages are ready.
- Updated Docker Compose to health-check `/languages` and wait for translator readiness before starting the app. The first boot may download language models.
- Added brief startup retries and a manual retry button beside the language selector so a slow translator startup does not leave the app permanently stuck on English.
- The language dropdown is populated from the translator's real installed English target-language list. Unsupported languages/dialects are not presented as available.
- Confirmed the standalone preview is illustrative only; it cannot perform live translation without the backend and translator service.
- Voter identity responses remain fail-closed: only non-anonymous voters with `name_moderation_status=approved` are returned with name/photo/username/ID. Rejected, manual-review, pending and unverified voters stay hidden while their vote totals remain included. Existing database participant records default to pending until the trusted giveaway worker sends an approval status.
