# ZEVIX Creator Platform — Giveaway Operations MVP

A responsive Telegram Mini App and independent Creator Creator Portal with a FastAPI backend. This package is a separate service; it does not modify the existing ZEVIX production giveaway bot.

## What is included

- Public Discovery for active giveaways whose ZEVIX-connected creators explicitly opt in to public listing.
- Public Free-access winner reports for ended, published campaigns: winner display names, participant totals and total votes.
- Creator campaign reports on both Free and Premium accounts. The creator can see the recorded winner's Telegram ID in their own report; public reports never expose full Telegram IDs.
- Automatic Telegram numeric-ID detection through a signed Mini App `initData` value checked on every protected request. ZEVIX does not create ZEVIX login sessions, bearer tokens, passwords, cookies or a logout flow.
- User Profile with Telegram identity, profile photo when supplied, Creator ID, membership and participation summaries.
- Private participation history. Voter names, photos and IDs are shown only inside the specific giveaway the signed-in user entered, and only for recorded non-anonymous votes. Anonymous votes remain aggregate-only; named non-voter lists are not disclosed.
- One active bot slot per Premium Creator ID, encrypted token storage, eligible replacement records, recovery status and audit logging.
- Premium-only bot connection/management and campaign publishing. Free users can still view campaign participation, vote totals and winner reports.
- A practical Premium catalogue related to actually running giveaways: multi-channel campaign management, scheduled start/end, custom eligibility and channel checks, duplicate-entry protection, participant export, giveaway/winner announcement cards, closing/result reminders, moderator roles, and review/disqualification queue.
- Telegram slash-command menus registered using Bot API `setMyCommands`: public commands for private chats and groups, owner-only commands in the connected owner's private chat, plus Hindi command descriptions.
- Multilingual interface translation through the bundled LibreTranslate service. Auto mode uses Telegram language first, then browser language; the dropdown is populated from languages actually installed and advertised by the translation server. The app retries briefly at startup and exposes a manual retry control. No anonymous third-party translation fallback is used.
- Request timeouts, public-response caching, pagination, lazy profile-photo loading and retry-friendly loading states.

## Telegram commands

**Everyone**

- `/start` — open/start the bot
- `/help` and `/commands` — show the available commands
- `/settings` — open Creator settings
- `/language` — open the Mini App language selector
- `/results` — show the latest published giveaway result and vote total
- `/winners` — show the latest confirmed winners

**Connected bot owner, private chat only**

- `/newgiveaway` — open the campaign manager
- `/mygiveaways` — list recent campaigns
- `/participants GIVEAWAY_ID` — show recent participants for an owned campaign
- `/endgiveaway GIVEAWAY_ID` — mark an owned live/scheduled campaign as ended

On bot connection, ZEVIX calls Telegram `setMyCommands` for private chats, groups and the owner's private chat. If the menu is stale, use **Sync / commands menu** in Bot Management. The bot must have a working HTTPS webhook to process commands. Set `ZEVIX_PUBLIC_BASE_URL` to the deployed HTTPS origin; without this, Telegram's menu suggestions can be registered, but this service will not receive command updates. The menu is a Telegram client feature; typing `/` in a different chat will show that chat's available bots/commands, not necessarily this bot's commands.

## Free and Premium boundaries

- Free: public discovery, private campaign history, total vote counts, and basic winner reports.
- Premium: one bot connection slot, campaign publishing, and the practical advanced campaign-time tools listed above.
- Premium belongs to the Creator ID and cannot be resold, gifted, transferred or granted by the customer. Only the authenticated ZEVIX Master Owner can grant/revoke entitlements.
- A policy-related Telegram restriction must go through Telegram's official review process. Bot replacement is only for legitimate deletion, compromise or technical replacement cases allowed by Telegram.

## Multilingual setup

The Mini App auto-detects Telegram `language_code` first, then the browser language. Manual selection is also available. The project includes a self-hosted LibreTranslate service in `docker-compose.yml`; it is the translation engine, not just a browser-side label switch. Run the complete Compose stack (see below) so the app and translator are hosted together. The translator reports the language models actually available through `/languages`; the Mini App only offers those languages and includes startup retries plus a manual retry button.

LibreTranslate's default installation loads all language models available in its Argos language-model catalogue. This is not literally every language or dialect in the world; unsupported languages are not shown as available. The service may take longer on its first start while language models are downloaded. Docker Compose health-checks the translator before starting the app. See the official [installation guide](https://docs.libretranslate.com/guides/installation/) and [supported language models](https://docs.libretranslate.com/guides/supported_languages/).

For a separately hosted translation server, set `ZEVIX_TRANSLATION_API_URL` to its private base URL (without `/translate`) and optionally set `ZEVIX_TRANSLATION_API_KEY`. There is deliberately no MyMemory or other anonymous external fallback. Only interface labels are sent to the translation service; names, Telegram IDs, voter identities, giveaway titles and other user-generated content are intentionally excluded. If the translation service is not running, the app clearly falls back to English and shows a retry control instead of claiming translations are available.

## Setup and run locally

For the complete app **with multilingual translation enabled**, configure `.env` first and start both services together:

```bash
cp .env.example .env
docker compose up -d --build
```

The app container waits for LibreTranslate's `/languages` endpoint to become healthy. On first start, LibreTranslate may download its language models before the Mini App language menu becomes ready. Configure HTTPS through your reverse proxy before setting the Mini App URL in Telegram.

For backend-only development without Docker, run:

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Without a separate LibreTranslate service configured, backend-only mode is English-only. Open `http://127.0.0.1:8000`. The standalone preview includes clearly fictional sample cards and reports; it cannot call the translation API by itself. API docs are at `/api/docs`.

## Configure Telegram numeric-ID detection

1. Create a central ZEVIX System Bot independent from customer-owned bots.
2. Set `ZEVIX_SYSTEM_BOT_TOKEN` and `ZEVIX_MASTER_OWNER_TG_ID` in `.env`.
3. Generate a Fernet key and set `ZEVIX_BOT_TOKEN_ENCRYPTION_KEY`.
4. Deploy the portal behind HTTPS and configure its Mini App URL in the central System Bot.
5. Set `ZEVIX_PUBLIC_BASE_URL` to the same public HTTPS origin. This is also used for connected customer-bot webhooks.
6. Use persistent storage for `ZEVIX_DATABASE_PATH`; keep database and encryption-key backups separate.
7. Optionally set up the translation service variables described above.

Numeric-ID verification becomes available only after the central System Bot token is configured. Opening the Mini App supplies the signed Telegram identity data; the backend checks it per request and creates no ZEVIX identity detection session. The backend verifies Telegram `initData`; the browser cannot decide whether someone is the Master Owner.

## Results and giveaway data

- `GET /api/creator/giveaways/{giveaway_id}/report` is available to Free and Premium creators who own that campaign. It includes private Telegram IDs for the creator's recorded winner entries.
- `GET /api/discovery/reports` and `GET /api/discovery/giveaways/{giveaway_id}/report` provide public result summaries only for campaigns the creator opted into discovery. Full Telegram IDs and internal Creator IDs are not exposed.
- Winner reports reflect outcomes recorded by the connected giveaway worker. This MVP does not independently run a random winner draw or decide the winner; the worker must sync the final outcomes.
- Public Discovery is not a Telegram-wide crawler. Only active campaigns explicitly connected to ZEVIX and opted into public listing are shown.

## Trusted worker integration

Trusted bot workers submit participant and vote events to `/api/internal/giveaways/{giveaway_id}/participants` and `/api/internal/giveaways/{giveaway_id}/votes` using `X-ZEVIX-INGEST-KEY`. Configure `ZEVIX_EVENT_INGEST_KEY` with a long random secret shared only with trusted worker services. These endpoints remain disabled until that key is set. Non-anonymous vote identities are shown only to a participant in that exact giveaway and only when the trusted worker marks the voter display name `approved`. Rejected, pending, manual-review and unverified names are hidden from the voters list, while their vote totals remain counted; anonymous votes are never identified.

## Important boundaries

- Existing live production bot files and settings are not modified by this project.
- Telegram's original DM conversation history cannot be transferred to a replacement bot. Users must open the new bot and press Start; stored ZEVIX records can be re-associated through a future signed migration flow.
- Sample UI entries are examples, not live campaigns or real Telegram users.
- Bot tokens are encrypted at rest and never returned by Creator endpoints. Never expose the encryption key or tokens in logs or browser code.

## Tests

Run `python -m pytest -q` from this directory. The current test suite covers Telegram authentication, tenant privacy, Premium access control, Free result reports, LibreTranslate availability, supported-language discovery, fail-closed voter moderation and slash-command registration.

## Production hardening still required

This is an MVP foundation, not a certified production service. Before real customers: use PostgreSQL for multi-worker deployments; configure strict CORS, origin/CSRF controls and rate limits; store encryption keys in a managed secret store with rotation; add durable queues and isolated bot workers; implement signed, expiring, replay-protected migration links; test backup restoration; verify all webhook flows; and complete an independent security review.


## Numeric-ID-only identity model

- On each Mini App open, Telegram provides a signed `initData` payload containing the user's numeric Telegram ID and optional profile fields.
- The browser sends that payload in `X-Telegram-InitData` on each protected API request. The server verifies the Telegram signature and resolves the Creator record by numeric Telegram ID.
- ZEVIX creates no account login session, bearer token, password, cookie, or logout endpoint. It does not log the person in or out of Telegram. The Mini App must be opened from inside Telegram because Telegram is the source of the signed numeric ID; ZEVIX itself has no login or logout flow.
- Existing session rows from earlier preview builds are removed when the database schema initializes.
- Creator overview is part of the single Home page. There is no separate Guest Explorer or Recovery Center. A returning user’s records are automatically matched by the same Telegram numeric ID when they send /start to a connected bot or open the Mini App.

## Automatic language translation

The app detects `language_code` from Telegram Mini App data first, then falls back to the browser language. Full translation requires the bundled LibreTranslate container or another configured LibreTranslate-compatible server. The frontend fetches the real supported-language list, retries on startup, and provides a manual retry control if the translator is still downloading models. It does not use MyMemory or a different anonymous fallback. The standalone HTML preview cannot translate on its own because it does not include a translation server; test full language switching with the backend and Compose services running.
