# ZEVIX Feature Matrix — Hinglish

Is matrix mein source-code status diya hai. "Source included" ka matlab feature source tree mein hai; ye live Telegram deployment ya real-token verification ka claim nahi hai.

## 1. Telegram Bot — original source modules retained

| Feature | Source status | Expected behaviour |
|---|---|---|
| Telegram-backed storage | Included | Records/audit events private storage chat aur local persistent snapshot/cache ke through maintain |
| Startup recovery | Included | Persisted snapshot se normal restart recovery |
| Mandatory membership gate | Included | `/start` se pehle configured required channel membership check |
| Giveaway create/manage | Included | Host channel selection and existing Bot creation/manage flow |
| Host dashboard | Included | Participants, votes, reviews, leaderboard, analytics, end controls |
| Scheduling / auto-end | Included | Existing scheduler and background task flow; exact end-time depends on saved campaign record |
| Multi-channel manager | Included | Connected channel ownership and bot posting permission checks |
| Participant registration | Included | Telegram deep-link se campaign enter |
| Name moderation | Included | Local filters + Groq moderation/key-pool; ambiguous/error results manual review |
| Image protection | Source + separate review flow | Optional photo moderation; its own PHOTO_REVIEW record and Approve/Reject buttons; photo decision never changes participant entry status; shared review cards mask identity. Groq name and vision models are configurable; current default models are preview-tier, so test availability, account access and pricing before use |
| Manual review | Included | Authorized Owner/Moderator actions; first decision wins; stale decision buttons become harmless |
| Privacy masking | Included + re-audited | Pending/rejected name and full Telegram ID hidden in shared name/photo review cards, host dashboards and Creator projection; Main Owner gets full identity privately |
| Host vote adjustments | Included | Add/remove/undo vote commands with audit |
| Duplicate protection | Included | Atomic unique record logic; self-vote denied in current source |
| Leaderboard / tie picker | Included | Public/basic and host/Premium views, winner and tie selection |
| Export | Included | CSV, XLSX, JSON and vote details |
| Premium plans | Included | Owner grant/revoke/renewal and expiry tracking |
| Payments | Present but disabled by default | `PAYMENTS_ENABLED=false`; do not enable for test without a separate decision |
| Role-based access | Included | Numeric Telegram IDs and Owner/Host/Review/Payment/Channel roles |
| Audit logs | Included | State-changing operations recorded |
| Backup / restore | Included | Encrypted snapshot commands and restore tooling; key must be separately protected |
| Health checks | Included | Existing health monitoring and Owner alerts |
| Premium emoji/style | Included | Custom emoji/style helpers retained |
| Rate limiting | Updated source | PTB `AIORateLimiter` configured at global 25 req/s with up to 3 RetryAfter retries; dependency extra included |
| Creator Mini App shortcut | Included | Bot home menu exposes HTTPS WebApp button when configured |

## 2. Voting flow — revised to the requested architecture

1. Public channel post displays a **VOTE** button.
2. Button is a Telegram deep link to `https://t.me/<bot>?start=vote_<opaque-participant-id>`.
3. Bot DM validates the entry/campaign and asks the voter to confirm.
4. Membership is checked before accepting the vote.
5. API unknown / timeout / RetryAfter is not treated as confirmed non-membership and never counts a vote; user is told to retry.
6. Bot storage records the accepted vote. The Creator projection event is added to the background outbox.

### Campaign-level voting modes

| Host selection when creating a new campaign | Rule |
|---|---|
| Multi ON | One vote per contestant per Telegram account |
| Multi OFF | One total vote per Telegram account for that campaign |

- Participant Mini App has no vote button, vote submission form, or Multi ON/OFF selector.
- The published Bot campaign record is authoritative. Creator event payload cannot override the mode.
- Legacy campaigns default to ON; no automatic rule rewrite is performed.

## 3. Moderation flow

| State | Expected result |
|---|---|
| Approved | Entry eligible for channel publish |
| Rejected | Entry excluded; rejection status is not a public name |
| Manual review | Pending card includes authorized decision controls |
| Approve | First authorized decision commits once; publish path is idempotent |
| Reject | First authorized decision commits once; pending keyboards are removed |
| Duplicate/stale click | No second state transition |
| AI provider error/ambiguous outcome | Manual review, not blind auto-approval |

## 4. Creator Mini App — source pages

| Page | Behaviour |
|---|---|
| Overview | Real account-linked counts from backend; no seeded totals |
| Discover | Publicly discoverable campaign records only |
| Campaigns | Bot-synced read-only campaign records and stored voting rule |
| Bot Manager | Separate customer bot connection; Premium-gated; system bot token rejected |
| Channels | Observed/synced channels and status |
| My Activity | Own participation and available result history |
| Features | Module entitlement settings from backend |
| Premium | Existing entitlement and expiry view; payments remain disabled |
| Support | Create/read own support tickets |
| Promo Code | Redeem a valid owner-created code |
| Master Console | Owner-only overview, support triage, promo-code creation and audit |
| Profile | Telegram-derived display name, username, ID, avatar and entitlement |

### Identity handling

- No user-facing login form, password, email, OTP or manual ID entry.
- Telegram WebApp's signed launch data is automatically read inside Telegram.
- Backend validates signature and freshness on private API requests.
- Opening from a normal browser without Telegram launch context shows the "Open ZEVIX bot" route, not a fake signed-in profile.

### Mini App and voting

- Voting is deliberately absent from the Mini App.
- Mini App displays vote totals/history from Bot-synced records only.
- "Create in bot" opens the Bot; Bot's creation workflow remains authoritative.

## 5. Bot ↔ Creator integration

| Event | Behaviour |
|---|---|
| Campaign created/ended | Queued to persistent outbox and projected into Creator |
| Participant created/updated | Status and safe display fields synced |
| Participant pending/rejected | Name masked in Creator projection |
| Vote accepted | Vote event sent asynchronously and idempotently |
| Channel connected/removed | Channel association event synced |
| Creator API down | Bot event remains pending and retries; vote path does not await Creator |

The Creator DB is a projection, not a replacement for original Bot storage.

## 6. Not included / not guaranteed

- IP-based duplicate or multi-account detection. Bot API doesn't expose the vote callback user's IP; VPN/shared networks would make IP-only blocking unreliable anyway.
- A guarantee that one human cannot own more than one Telegram account.
- Telegram-wide group/channel search or directory.
- A Creator UI that independently publishes a Telegram giveaway; create/publish is in the Bot.
- Translation beyond English unless a supported LibreTranslate-compatible endpoint is configured.
- Custom Premium emoji entitlement IDs or a complete billing/checkout workflow. Payment code exists but is disabled by default.
- Production active-giveaway migration, external webhook changes, live Telegram delivery or Railway deployment.


## 7. Latest regression validation (2026-12-14)

- Main commit: `fbfff494b991676f43f19d372ae2f71599198ace`; reliability PR #2 has been merged.
- Post-merge GitHub Actions: **6/6 jobs passed** ([run 49255888752](https://github.com/xenpu04/voting-bot-/actions/runs/49255888752)).
- Telegram Bot suite: **243 passed**.
- Creator API / Mini App suite: **43 passed**.
- VPS Manager suite: **36 passed**.
- Total: **322 passed**.
- Both service Docker builds, Creator frontend JavaScript syntax and Python compile checks passed.

These are automated CI checks, not proof of live Telegram or Groq service behaviour. No live BotFather token, live Telegram updates, public Railway deployment or production data was used. The current authoritative Bot storage is still in-memory with full JSON snapshots; million-scale concurrency is not certified. A transactional PostgreSQL storage design and measured load test are required before high-volume production claims. See `docs/SCALABILITY-AND-EDITOR-SETUP.md` and `TEST-REPORT.md`.

