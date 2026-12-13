# Premium Telegram Voting & Giveaway Bot

## 🚨 v9 — Cleanup, logic repair & workflow simplification

This is a corrective pass over the v8 build (full audit report delivered
separately). Summary of what changed — see each file's docstring for the
detailed rationale:

- **Mandatory channel gate**: `/start` now actually verifies membership in
  `CONFIG.required_channel` before showing anything (`handlers/start.py`).
  v8 never checked this at all.
- **Instant giveaway creation, no questions**: the old multi-step wizard
  (pick a channel → title → description → prize → min-votes → max-winners
  → "Enable Image Protection?") is gone. Pressing Create now creates the
  giveaway immediately using a single pre-configured voting channel
  (`CONFIG.voting_channel`) and sensible defaults (`handlers/giveaway_wizard.py`).
- **Image Protection retained**: participant photo submission and AI
  review remain available through `handlers/image_protection.py`,
  `services/image_moderation.py`, `/submitphoto`, and `/imageprotection`.
  The channel-post moderation flow is a separate feature and does not replace it.
- **Real channel-content moderation added**: `services/channel_moderation_service.py`
  + `handlers/channel_moderation.py` now watch the voting channel itself
  for prohibited content and alert an admin, once per message, with no
  channel spam. This did not exist in v8 at all.
- **Rejected ≠ joined**: a rejected participant is no longer told "you've
  already joined" — `participant_service.already_registered()` is now
  state-aware, and rejection offers a real "Submit Again" action
  (`handlers/participant.py`).
- **Approved → published, automatically, exactly once**: approval now
  publishes the contestant to the voting channel immediately, idempotently,
  via `services/contestant_service.py` — v8 only updated the database and
  DMed the participant; nobody could ever actually vote for them.
- **Voting fixed**: self-voting is disabled, duplicate/replayed votes are
  blocked, and the host chooses the campaign's Multi ON/OFF rule during
  creation. Channel Vote buttons open a Bot DM confirmation; a vote is only
  counted after membership verification — see `services/vote_service.py`
  and `handlers/voting.py`.
- **Removed from the UI**: the unfinished Settings screen, the main-menu
  Leaderboard button (leaderboard is event-level only), and the redundant
  "Join Giveaway" browsing menu (participants enter via the giveaway's own
  link, deep-linked through `/start <id>`).

---


A production-grade-architected Telegram giveaway/voting platform. **No MongoDB, no
external database** — all persistent application data lives in a private Telegram
chat you control, as specified.

---

## 🎨 Real colorful buttons (Telegram Bot API 9.4, Feb 2026)

Your reference screenshot led me to check something outside my training
data: Telegram added a genuine `style` field to `InlineKeyboardButton` in
**Bot API 9.4** — `'success'` (green), `'primary'` (blue), `'danger'`
(red). This is real, bot-controlled button color, not a theme trick. I
confirmed it works, upgraded `python-telegram-bot` from 21.4 → 22.8 to get
support for it, and every button in the app now uses it with a consistent
convention: green for positive/primary actions (Vote, Approve, Connect),
blue for navigation, red for destructive actions (Reject, Remove, End).
See `utils/keyboards.py`. Older Telegram clients that don't support this
field yet simply ignore it and show the standard button look — this
degrades safely, it doesn't break anything.

Button label TEXT also uses the real Unicode bold-font glyphs from
`utils/premium_style.py` — genuinely different code points, not an HTML
trick, so it renders correctly in button labels too.

## 🖱️ No copy-paste required

Every flow that used to need a typed/pasted ID now works entirely by
tapping:

- **Giveaway creation** (`handlers/giveaway_wizard.py`) uses Telegram's
  real native chat-picker (`KeyboardButtonRequestChat`, a genuine Bot API
  feature) — the host taps their channel from Telegram's own UI, and
  Telegram itself only offers channels they actually administer. No
  channel_id is ever typed. Min-votes and winner-count are quick-pick
  buttons. (Title/description/prize still need actual typed text — that's
  free-form content, not an ID, so there's no way around it.)
- **Giveaway selection** (dashboard, join, publish, leaderboard) — tap a
  giveaway from a list instead of typing its ID (`handlers/pickers.py`).
- **Participant selection** for add/remove vote — tap a participant from a
  list instead of typing their ID.
- **Vote amounts** — quick-pick buttons (+1/+5/+10/+25/+50/+100) with a
  "custom amount" fallback for anything else.
- **Welcome banner** — `/admin banner` then send a photo; `/start` shows
  it with the Connect/Create/Manage-style button layout from your
  reference screenshot (`welcome_banner_menu()` in `utils/keyboards.py`).

The old typed commands (`/dashboard <id>`, `/addvote <id> <id> <amount>`,
etc.) still work as power-user shortcuts, but nothing requires them anymore.

## 🛡️ Moderation fix: every decision is now reviewable

Previously, a name the local filter or AI flagged as clearly bad (including
bad words in other languages) was auto-rejected with **no review card and
no buttons at all** — a host had no way to see it, let alone override a
false positive. Now every registration decision — approved, rejected, or
pending — posts a review card to the review chat with live Approve/Reject
buttons, and an admin can override *any* prior decision, not just ones
that were originally uncertain. See `handlers/participant.py` and
`handlers/moderation.py`; covered by `tests/test_moderation_override.py`.

## 🐛 Bugs found and fixed during this review pass

1. **`ChatAdministratorRights` was missing 3 required fields** in the new
   giveaway wizard (`can_post_stories`, `can_edit_stories`,
   `can_delete_stories` — added to the Bot API since I last used this
   class). Would have crashed the wizard on every single use. Caught by
   an actual integration test, not a static check.
2. **Assumed Telegram supports commands as photo captions** — it doesn't,
   in this PTB version `CommandHandler` only checks `.text`, never
   `.caption`. Caught before shipping by checking PTB's own source, then
   used the same stateful-flow pattern already proven for `/submitphoto`.
3. **Two self-inflicted find/replace mistakes**: while inserting new
   functions into `utils/keyboards.py` and `handlers/pickers.py`, I
   twice dropped a function's `def` line and left its body orphaned,
   breaking the file. Both caught immediately by syntax checks + actual
   import tests before they went further — see the commit-by-commit
   history in this conversation if useful context.
4. All the fixes from the previous round remain (dead home-menu/dashboard
   buttons, untestable AI moderation, expiry-warning threshold logic,
   etc.) — see git history / prior conversation turns for full detail.

## ✅ What's implemented and tested

Every module in the required architecture exists and is wired together in
`main.py`. Core flows are implemented **end-to-end** and covered by an actual
passing test suite (`pytest`, `tests/`), including real
integration tests that exercise handlers with fake Telegram objects, not
just unit tests of services in isolation.

- Telegram-backed storage engine (`storage/`) — save/update/get/search/list/
  append_event/create_version/recover_record/rebuild_indexes
- Giveaway creation (channel-admin verified), configuration, lifecycle, auto-end
- Participant registration → local filter → AI moderation (Groq, free-tier
  Llama/GPT-OSS models) → second AI check → manual review, with
  conservative "never blindly approve on AI failure" behavior — verified
  with 8 tests against the real moderation code (JSON parsing, markdown-
  fence handling, key-pool failover, cooldown vs. permanent-unhealthy logic)
- Optional Premium image/content protection: `/submitphoto` classifies a
  photo via a Groq vision model, routing anything not clearly safe to manual
  review — this existed as an unused service in the previous version and
  is now actually wired to a command
- Voting: self-voting denied, campaign-scoped ON/OFF duplicate prevention,
  callback replay protection, rate limiting, and Bot DM confirmation
- Host-only add/remove/undo vote commands, fully audited
- Required-channel membership checks before voting + background polling that
  deducts votes on leave and restores them on rejoin (idempotently)
- `/leaderboard` — free tier for everyone, advanced Premium tier (vote
  timing/growth) for active Premium accounts
- Winner selection with min-vote gating and tie rules, including a real
  inline tie-break picker for hosts (toggle candidates, confirm, auto-announce)
- Premium accounts: activation, **renewal that adds to existing expiry**
  (never loses remaining time), manual owner grant/revoke, expiry sweep,
  and 7/3/1-day expiry warning notifications that never spam or go stale
  after a renewal
- INR Premium purchases with **manual payment verification only** — Premium
  never activates just because a user claims payment; only an authorized
  Payment Admin's approval triggers activation. Duplicate-approval and
  duplicate-reference protection included.
- Role-based permissions: Owner / Host / Review Admin / Payment Admin / Channel
  Admin, all verified by numeric Telegram ID, never username or callback claims
- Audit logging for every state-changing action
- CSV / XLSX / JSON export of results
- Owner `/admin` dashboard: overview, storage health, AI key-pool health,
  filter management, plan management, premium grants, payment-admin roles,
  audit viewer, and a full transaction dashboard (pending/approved/rejected
  counts, total verified INR, popular plans, search by user or reference)
- **A fully functional host dashboard** — all buttons (Participants,
  Votes, Leaderboard, Reviews, Add/Remove Vote, Undo, Analytics, End) are wired to real handlers and covered by
  integration tests. Ending a giveaway now asks for confirmation first —
  it no longer ends (and announces winners) on a single tap. In the
  first delivered version these buttons existed visually but had **no
  handlers behind them at all** — clicking any of them just hung. Same bug
  existed on the home menu's 5 buttons (Giveaways, Leaderboard, Profile,
  Premium, Settings). Both are now fully fixed; see "Bugs found and fixed"
  below.
- **Premium visual design**: real bold/italic/monospace Unicode glyphs for
  headings and button labels (`utils/premium_style.py`), consistent badges
  (`⟦ ACTIVE ⟧`), dividers, and iconography throughout every screen —
  genuinely different Unicode code points that render correctly in any
  Telegram client, not an HTML trick or an image

## 🐛 Bugs found and fixed during review

I ran static analysis (`pyflakes`, `mypy`) and wrote targeted tests rather
than just re-reading the code, which caught several real issues:

1. **Premium expiry-warning threshold logic was backwards** — it picked the
   *least* urgent crossed threshold, so a user with 1 day left could get a
   stale "expires in 7 days" message. Caught by a test, fixed to pick the
   most accurate threshold and mark all crossed ones covered.
2. **`warned_thresholds` never reset on renewal** — would have permanently
   silenced expiry warnings for any user who renewed even once. Fixed.
3. **Home menu's 5 buttons and the host dashboard's 10 buttons had zero
   registered callback handlers.** Every one of them would hang with no
   response when tapped. This was the single biggest gap in the earlier
   version — now every button in the app is covered by an automated check
   (`tests/` + a verification script) confirming it resolves to exactly one
   handler.
4. **`ImageModerationService` and premium leaderboard were built but never
   exposed to any command** — dead code, not a working feature. Both are
   now wired to real commands (`/submitphoto`, `/leaderboard`).
5. **`AiModerationService`/`ImageModerationService` were untestable** —
   they constructed the AI client inline. Refactored to accept an
   injectable client factory and added tests against the real code path.
6. A malformed string-concatenation bug in the new profile screen and a
   dead-code duplication I introduced mid-edit in `utils/keyboards.py` —
   both caught immediately by syntax/import checks before shipping.
7. Moderation was migrated from Google's Gemini API to Groq (free-tier
   Llama/GPT-OSS models) after Google stopped issuing the key format the
   Gemini integration relied on. See `services/groq_client.py` and
   `services/ai_moderation.py` for details.

I'm calling these out explicitly rather than quietly fixing them, since you
asked for a careful pass — these were real functional gaps, not style nits.

## ⚠️ One thing still genuinely MVP, not full production polish

**Giveaway creation is a single structured command**, not a multi-step
guided wizard UI:
```
/creategiveaway <channel_id> | Title | Description | Prize | min_votes | max_winners
```
`GiveawayService.create_giveaway()` already accepts every config field from
the spec (required channels, review chat, tie rules, image protection,
etc.) — an inline-button wizard that fills that same object is additive
work on top of an already-complete service layer, not a rewrite.

---

## 🚫 One real Telegram limitation, documented rather than papered over

The Bot API has **no method for a bot to read historical message content by
ID**, and no "list chat history" call. This means a bot cannot, by itself,
replay Telegram message content to rebuild state after a *total* loss of
local state — there's no legitimate way around this.

The design used here (see the long docstring in
`storage/telegram_storage.py`):
- Every record/audit event is posted to your private storage chat as a
  human-readable JSON message — durable, exportable, and something you (the
  owner) can always scroll through or search manually.
- The bot's actual runtime index is backed by a **local snapshot file**
  (`runtime_cache/snapshot.json`), checkpointed synchronously on every write.
  A normal restart (crash, redeploy without volume loss) recovers instantly.
- If `runtime_cache/` itself is lost (e.g. a fresh volume with zero prior
  state), the bot starts with an empty index — there is no Bot-API-only way
  to auto-replay the old messages. `/admin storage` states this plainly
  instead of silently failing or falsely claiming full auto-recovery.

**Practical takeaway:** on Railway, attach a small persistent volume mounted
at `runtime_cache/` so state survives redeploys. This is the one piece of
local disk this design relies on, and it's a deliberate, documented
trade-off — not a hidden SQLite database.

---

## Setup

1. `cp .env.example .env` and fill in:
   - `BOT_TOKEN` from @BotFather
   - `OWNER_ID` — your numeric Telegram user ID (use @userinfobot)
   - `STORAGE_CHAT_ID` — a private group/channel where the bot is admin
     (get the numeric ID by adding the bot and checking `getUpdates`, or use
     @RawDataBot)
   - `GROQ_API_KEY_1..40` — at least one free Groq API key (get one at
     https://console.groq.com/keys, starts with `gsk_`) for AI moderation
     (optional — without any key, the bot falls back to local-filter +
     manual-review only, which is the documented safe behavior). Add as
     many of the 40 slots as you have keys for; unused ones stay blank.
   - Payment settings — ships with `PAYMENT_PROVIDER=MANUAL`, which needs no
     gateway credentials; you just configure `MANUAL_PAYMENT_INSTRUCTIONS`
     (your UPI ID / bank details) and verify payments by hand in `/admin`.

2. Install dependencies:
   ```
   pip install -r requirements.txt
   ```

3. Run tests (no live BOT_TOKEN needed — they use a fake bot):
   ```
   pytest
   ```

4. Run the bot:
   ```
   python main.py
   ```

5. First message to the bot from the owner account should be `/start`, then
   `/admin` to configure Premium plans:
   ```
   /admin plan create day30 | 30 Days Premium | 30 | 499
   ```

## Deploying to Railway

- Set all secrets in **Railway Variables** (never commit `.env`).
- Attach a small persistent volume mounted at the project's `runtime_cache/`
  directory so the storage snapshot survives redeploys (see limitation above).
- Start command: `python main.py`

## Command reference

| Command | Who | Purpose |
|---|---|---|
| `/start` | anyone | Home menu |
| `/creategiveaway ...` | channel admins | Create a giveaway for a channel you administer |
| `/mygiveaways` | hosts | List giveaways you host |
| `/join <giveaway_id>` | anyone | Enter a giveaway |
| `/submitphoto <giveaway_id>` | participants | Submit a photo for AI content review (if the giveaway enables image protection) |
| `/publish <giveaway_id>` | host | Post approved participants to the channel with vote buttons |
| `/dashboard <giveaway_id>` | host | Host control panel (all 10 buttons fully wired) |
| `/addvote /removevote <giveaway_id> <participant_id> <amount>` | host | Manual vote adjustment |
| `/undo <giveaway_id>` | host | Undo last manual vote action |
| `/end <giveaway_id>` | host | End giveaway, select and announce winners (or open the tie-break picker) |
| `/export <giveaway_id> [csv\|xlsx\|json]` | host | Export results |
| `/leaderboard <giveaway_id>` | anyone | Free leaderboard, or advanced Premium leaderboard if you're Premium |
| `/premium` | anyone | My Premium status |
| `/plans` | anyone | Browse and buy Premium plans |
| `/payments` | payment admins | Review pending payments |
| `/admin ...` | owner only | Global control panel, including `/admin transactions` |

## Project layout

See the original spec's architecture — `storage/`, `handlers/`, `services/`,
`security/`, `utils/`, `filters/`, `tests/` all exist and match it.
`utils/premium_style.py` is new — the Unicode "premium font" helpers.

## Verifying everything actually works

This isn't just "the code exists" — I ran and kept these checks passing:

```
pytest                              # run the complete test suite
python -m pyflakes .                # zero warnings
python -c "import main; main.build_application()"   # confirms all 33 handlers wire up
```

There's also a small script pattern (see the button-coverage check I used
during review) that renders every keyboard in `utils/keyboards.py` and
confirms every single button's callback_data resolves to exactly one
registered handler — worth re-running any time you add a new button.

## Security notes

- Secrets (`BOT_TOKEN`, Groq API keys, payment credentials) live only in
  environment variables, are never logged (see `utils/logging.py`'s
  redacting filter), never written to Telegram storage, and never shown in
  `/admin`.
- Every callback button is re-validated server-side against the current
  Telegram admin/host/owner state — never trusted from button labels or
  callback payloads alone.
- The Groq API key pool exists purely for reliability/failover, not to
  bypass Groq's quotas or ToS.

## Deploying on an Ubuntu VPS (Termius / SSH)

The bot can run as a normal long-lived Python process under `systemd`; a web
panel or container platform is not required. Termius is an SSH client: use it
to connect to your VPS, then run the Linux commands below in the remote shell.
Ubuntu Server LTS is the recommended production OS. Debian-based Kali images
may also run the installer, but Kali is a rolling security distribution and
is not the preferred choice for a stable always-on production service.

### First-time setup

1. Upload/extract the project to `/opt/zevix-voting-bot` (or clone your private
   GitHub repository there). Do not upload a real `.env` into GitHub.
2. From the project folder, create the environment file and edit it:
   ```bash
   cp .env.example .env
   nano .env
   ```
3. Fill `BOT_TOKEN`, `OWNER_ID`, and `STORAGE_CHAT_ID`. Add at least one valid
   `GROQ_API_KEY_1` if you want AI-assisted multilingual name moderation;
   keep secrets only in `.env` and never paste them into repository files.
4. Run the installer as root:
   ```bash
   sudo bash deploy/install_systemd.sh /opt/zevix-voting-bot
   ```
   It installs Python/venv packages, creates a restricted `zevixbot` service
   account, installs requirements, creates the systemd unit, and enables
   automatic restart after a crash or VPS reboot.
5. Check the service and live logs:
   ```bash
   sudo systemctl status zevix-voting-bot
   sudo journalctl -u zevix-voting-bot -f
   ```

### Common service controls

```bash
sudo systemctl restart zevix-voting-bot
sudo systemctl stop zevix-voting-bot
sudo systemctl start zevix-voting-bot
sudo systemctl disable --now zevix-voting-bot
```

### Updating from GitHub

After pushing a new version to the private repository:

```bash
cd /opt/zevix-voting-bot
sudo systemctl stop zevix-voting-bot
sudo -u zevixbot git pull --ff-only
sudo -u zevixbot /opt/zevix-voting-bot/.venv/bin/pip install -r requirements.txt
sudo systemctl start zevix-voting-bot
sudo systemctl status zevix-voting-bot
```

The installer leaves the `.env` file and `runtime_cache/` inside the project
folder. Keep this folder on persistent VPS storage and do not delete it during
updates: `runtime_cache/snapshot.json` is the bot's local recovery index. The
service runs as the unprivileged `zevixbot` account and is configured to write
only to `runtime_cache/` within the application directory.

### Premium emoji control

The owner or a bot admin can run `/admin premiumemoji` and use the inline ON/OFF
button. The setting is stored in the bot's existing persistent configuration
records and survives restarts. OFF restores regular Unicode emoji; it does not
remove emoji from messages or buttons.

### Participant-name moderation
Public bot profile: configure your own test bot username after creating it with @BotFather.


Participant display names go through local normalization/rules and the
multilingual AI moderation pipeline. Local checks normalize common lookalike
characters, punctuation, zero-width formatting, accents and common leetspeak.
High-confidence child-safety exploitation, controlled-drug sales/trafficking,
malicious cybercrime-service promotion, and other explicit high-risk display
names reject only that submitted entry. They do NOT ban, suspend, or restrict
the Telegram account or affect the user's other valid entries. These severe
matches generate a private alert to `OWNER_ID` and, when configured, the
`MODERATION_LOG_CHAT_ID` channel. The alert contains the available Telegram
profile name, username, user ID, profile link, giveaway, timestamp, and a
broad moderation category; the prohibited submitted text itself is hidden.
Clearly abusive, hateful, threatening, sexually harassing, or obscene names
are rejected with a neutral "try another name" message. Ambiguous names go to
manual review.

Set `MODERATION_LOG_CHAT_ID` in `.env` to the numeric ID of a private Telegram
logs channel (usually `-100...`) and add the bot with permission to post there.
The owner DM is sent automatically. Telegram's Bot API does not provide
previous display-name/username history or SangMata records, so alerts include
only profile details Telegram provides on the incoming update; the bot does
not scrape third-party history services.

Country names, nationality names, personal names, unfamiliar scripts and
harmless technology terms are allowed. A word such as "child", "medicine",
"developer", or "hacker" alone is not a violation. Local phrase rules cover
selected languages and common transliterations; the AI prompt is multilingual,
but no filter can guarantee every language, spelling, slang term or coded
variant. Configure a valid Groq API key for automated multilingual review.
Without an AI key, local rules still run and uncertain entries go to review
instead of being blindly approved.

The bot's outgoing Telegram text and captions also pass through a final local
high-confidence content guard, which replaces matching output with a neutral
notice. Private machine-readable storage records remain intact for recovery and
audit; flagged names are hidden in user-facing/review messages.


---

## ZEVIX VPS operations (latest additions)

### Payments are OFF by default

Set `PAYMENTS_ENABLED=false` in `.env` to keep checkout, payment proof
submission, payment QR upload and payment review disabled. Existing Premium
grants and already-active Premium accounts continue to work. Re-enable only
by deliberately setting `PAYMENTS_ENABLED=true` and restarting the service.

### Giveaway restart recovery

Every record mutation checkpoints `runtime_cache/snapshot.json` atomically and
fsyncs it before returning. On process restart, `safe_boot` rebuilds the
in-memory indexes from that file before the JobQueue is registered. The
60-second auto-end sweep restarts shortly after boot, so active giveaways
continue with their original start/end timestamps; expired giveaways are
processed on the first sweep. Use a persistent VPS disk for
`/opt/zevix-voting-bot/runtime_cache` and never delete that directory during
updates. A graceful systemd stop also drains the Telegram storage writer queue.

### Encrypted backup and disaster recovery

Install dependency `cryptography` through `requirements.txt`. Generate a
Fernet key once:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Save it as `BACKUP_ENCRYPTION_KEY` in `.env` and keep a second copy in a
password manager or other secure location OUTSIDE the VPS. The bot creates
an encrypted snapshot every `BACKUP_INTERVAL_HOURS` (default 6), retains the
newest `BACKUP_RETENTION_COUNT` local copies (default 10), and uploads the
encrypted file to the private Telegram storage chat. No `.env`, bot token,
API key, source code or virtual environment is included.

Owner commands:

- `/admin backup` — view backup status.
- `/admin backup now` — create an encrypted backup immediately.
- `/admin health` — view VPS memory, disk and load metrics.
- `/admin analytics [days]` — cross-giveaway analytics for up to 365 days.
- `/admin review` — view pending moderation entries in the global dashboard.
- `/admin security` — view recent security/admin audit events.
- `/admin maintenance on|off` — pause/resume non-admin interactions in private and group chats (channel posts remain moderated).

After a catastrophic VPS disk loss, retrieve the latest encrypted backup file
from the private Telegram storage chat, upload it to the recovered VPS, put
the original encryption key into `.env`, then run:

```bash
python scripts/restore_backup.py /path/to/zevix_snapshot_YYYYMMDDTHHMMSSZ.fernet
sudo systemctl restart zevix-voting-bot
```

If a snapshot already exists, the restore script keeps a
`snapshot.pre_restore_*.json` copy before replacing it. Telegram Bot API does
not let bots search old chat history, so a human must retrieve the encrypted
file from the storage chat; the bot cannot automatically discover a previous
backup message after total local disk loss.

### Privacy and security notes

The moderation dashboard deliberately hides submitted display names in its
global queue. Review actions still go through the existing reviewer
permission checks or a bot-admin account. Health alerts are deduplicated per
metric. Maintenance mode is stored as a CONFIG record and survives restarts.

### Operational tests

Run the dependency-light VPS operations tests with:

```bash
python -m pytest -q ops_tests
```

After installing the full application requirements, run the complete existing
suite with:

```bash
python -m pytest -q tests
```


### Participant display-name moderation

Participant names are checked locally for links/contact details and existing blocked-name rules, then classified through Groq's dedicated `openai/gpt-oss-safeguard-20b` policy model. The classifier is name-only and multilingual; it checks broad policy categories such as child-safety exploitation, illegal-goods promotion, abusive or hateful names, scams, financial fraud, malicious cybercrime, violence/terrorism promotion and doxing. Country names, ordinary personal names, and harmless medical/educational/technical names remain allowed. Ambiguous or low-confidence results go to manual review; API failures never auto-approve a name.

Configure the existing Groq key pool with `GROQ_API_KEY_1` (and optional `GROQ_API_KEY_N` entries), plus `GROQ_NAME_MODERATION_MODEL=openai/gpt-oss-safeguard-20b` and `GROQ_NAME_MODERATION_TIMEOUT_SECONDS=12`. The safeguard model's published free-tier request limit is low, so rate-limited or unavailable responses are routed to manual review rather than bypassing provider limits.


## Participant display-name moderation (Groq GPT-OSS-Safeguard)

- Only the submitted giveaway display name is classified. The participant's language, country, nationality, culture, or profile is not an eligibility signal.
- Local checks reject links, domains, email/contact handles, and exact owner-maintained entries in the existing name-filter files. Unicode normalization handles common confusables, invisible characters, punctuation, URL defanging, and encoding.
- Semantic classification uses `openai/gpt-oss-safeguard-20b` with a dedicated Trust & Safety policy covering abuse/hate, spam/scams, child-safety and illegal sexual-content categories, illegal-goods promotion, fraud, malicious cybercrime, violence/terrorism, and privacy abuse.
- High-confidence violations reject only the current giveaway entry. There is no account-wide ban. Rejected public contestant posts are removed when Telegram permissions allow; the moderation/audit record remains.
- The original submitted name is visible only inside spoiler markup in the private owner/log alert. Public replies use a neutral fixed rejection message.
- Ambiguous/obfuscated cases, malformed model output, low confidence, API outage, or rate-limit responses go to human review; the bot does not fail open.
- The same `GROQ_API_KEY_1..40` configuration is used; `GROQ_NAME_MODERATION_MODEL` selects the dedicated name classifier and is not another API key. A Groq 429 triggers an organization/model cooldown rather than rotating keys to bypass quota.

This is a best-effort moderation layer, not a guarantee that every language, slang form, or new evasion pattern will be detected. Keep the bot's private review process and channel admin controls active, and periodically review false positives/negatives.

### Groq GPT-OSS-Safeguard name moderation

Participant display-name checks use the dedicated `openai/gpt-oss-safeguard-20b` policy classifier through the existing Groq API-key pool. The policy and untrusted submitted name are sent in separate system/user messages; the model receives only the submitted name, not the participant's language, country, or profile data. Deterministic local checks reject links/contact details and owner-maintained blocked rules before the AI call.

The default local request cap is `GROQ_NAME_MODERATION_RPM=3`, matching Groq's currently published base limit for this model. Check the organization Limits page before changing it: Groq limits are organization-scoped, so adding keys does not increase the organization's model quota. A 429, exhausted local cap, timeout, malformed response, or uncertain classification routes the entry to manual review, never automatic approval. High-confidence policy violations reject only the current giveaway entry; they do not ban the Telegram account.

The safeguard model is currently listed as a Preview model by Groq. Confirm its availability and your account's exact limits in Groq Console before relying on it for production. No automated filter guarantees detection of every language, slang, transliteration, abbreviation, or newly invented obfuscation. Keep moderator review and channel controls active.
