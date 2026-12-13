# ZEVIX — Complete Test Bot + Creator Mini App

Ye repository full source monorepo hai. Isme original ZEVIX Voting/Giveaway Bot, uploaded voting/moderation/test patches, aur ZEVIX Creator Platform Mini App ka backend + frontend included hai.

**Ye fresh test environment ke liye hai.** Production bot ka token, production database, private storage chat, ya current giveaways is package mein nahi hain.

## Project layout

- `bot/` — Telegram bot, handlers, storage, moderation, giveaway/vote services, jobs, tests, Dockerfile.
- `creator/` — FastAPI Creator backend, Mini App UI, internal event-ingestion API, tests, Dockerfile.
- `FEATURE-MATRIX-HINGLISH.md` — feature-by-feature source status.
- `RAILWAY-DEPLOY-HINGLISH.md` — Railway monorepo deployment instructions.
- `TEST-REPORT.md` — checks performed and limits.
- `SAFE-CUTOVER-HINGLISH.md` — production safety notes for a future, separately approved migration.

## Mini App behaviour

- Telegram ke andar bot menu se open hoti hai.
- Koi email/password screen, signup form, ya manual Telegram login button nahi hai.
- Profile Telegram WebApp launch context se automatically detect hoti hai. Backend har private API call par Telegram-signed `initData` validate karta hai. Ye background security verification hai, visible login flow nahi.
- Mini App vote submit nahi karti. Voting channel ke Vote button se bot DM khulta hai; bot campaign/entry identify karta hai, membership check karta hai, phir user confirmation ke baad vote count karta hai.
- Mini App campaigns aur activity ko Bot se sync hui read-only projection ke roop mein dikhati hai. Giveaway publish/create ka authoritative flow Telegram bot mein hai.
- No seeded campaigns, fake stats, demo profile, or fabricated vote counts. Empty database par empty states dikhte hain.

## Per-giveaway voting rule

Har **naye giveaway** ki creation ke waqt host Multi voting ON/OFF choose karta hai:

- **ON:** same Telegram account har contestant ko ek baar vote kar sakta hai; same contestant ko repeat vote block.
- **OFF:** same Telegram account us giveaway mein sirf ek total vote kar sakta hai.

Rule Bot storage mein save hota hai. Participants ise change nahi kar sakte. Legacy campaigns ka default ON rakha gaya hai taaki purane voting semantics preserve rahein.

## Source of truth and sync

Bot ka existing Telegram-backed storage original bot records ka authoritative source hai. Creator ka SQLite DB Mini App display/reporting projection hai.

Bot events persistent SQLite WAL outbox mein queue hote hain aur background retry ke through Creator API tak bheje jaate hain. Creator API unavailable hone par voting path us API ka wait nahi karta. Bot volume par `runtime_cache/` persist karna zaroori hai.

## Quick setup

1. Is repository ko ek **naye private GitHub repository** mein push karo.
2. Railway mein isi repository se do alag services banao:
   - Bot service root directory: `/bot`
   - Creator service root directory: `/creator`
3. Dono ki environment variables aur volume mount `RAILWAY-DEPLOY-HINGLISH.md` ke mutabik configure karo.
4. Naye BotFather test bot ko hi use karo. Dedicated test storage chat, test voting channel, test membership channel aur review channel banao.
5. Bot ko test channels mein required admin permissions do.
6. Creator service ka public HTTPS domain Bot ke `CREATOR_WEBAPP_URL` aur Creator config mein `ZEVIX_PUBLIC_BASE_URL` ke roop mein configure karo.
7. Dono services ko same `ZEVIX_EVENT_INGEST_KEY` / `CREATOR_EVENT_INGEST_KEY` share karna hoga.
8. `PAYMENTS_ENABLED=false` rakho.

## Important Railway rules

- Bot service exactly **one replica** rakho. Same token ke do polling workers Telegram `Conflict` error denge.
- Central ZEVIX bot long polling use karta hai. Usi token ko Creator Bot Manager ke webhook connection mein add mat karo. Source code isko reject karta hai.
- Bot persistent volume: `/app/runtime_cache`
- Creator persistent volume: `/srv/zevix/data`
- Creator service ka `ZEVIX_SYSTEM_BOT_TOKEN` test Bot service ke `BOT_TOKEN` ke barabar hoga, taaki signed Telegram Mini App data verify ho sake. Token sirf Railway server environment mein rahega; browser JS ko nahi bheja jata.

## Known boundaries

- IP-based or guaranteed multi-account detection nahi hai. Telegram Bot API bot ko callback voter ka IP address nahi deta. Duplicate protection Telegram numeric user ID ke basis par hai.
- Channel/group inventory sirf un chats ka hai jinhe bot ne observe kiya ya jahan connected bot/admin events aaye; Telegram ki global directory nahi.
- Mini App campaign creation/publishing UI Bot wizard ko open karta hai. Creator campaign list Bot se synced records read karti hai; woh independent Telegram giveaway create nahi karti.
- Additional interface languages ke liye external LibreTranslate-compatible provider configure karna hoga. Provider absent ho toh English-only state dikhai jaati hai.
- Bot suite ke 224 application/storage tests temporary Telegram import compatibility shim ke saath pass hue; real `python-telegram-bot` 22.8 handler runtime, polling/networking aur live Telegram callbacks yahan execute nahi hue. Creator ke 38 backend tests aur frontend JavaScript syntax check pass hue. Exact limits `TEST-REPORT.md` mein hain.
- Telegram API, real BotFather token, live channels, burst/load test, Railway deployment, and production DB restore have not been performed here.

**Production bot ko is test package se replace mat karna.** Production migration alag backup + staging + explicit cutover process se hi karni chahiye.


## Photo Review

Image protection uses a separate `PHOTO_REVIEW` record and dedicated Approve/Reject controls. A photo decision never changes the participant's giveaway-entry status. Shared review chats receive a masked account reference; the Main Owner receives full identity details privately. A second photo cannot create another pending review while the first is unresolved.


## Groq image moderation model

Image moderation defaults to `qwen/qwen3.8-27b`, configurable using `GROQ_IMAGE_MODERATION_MODEL`. Groq lists this model as preview tier, so check model availability, account access and pricing in your Groq Console before enabling Image Protection. If the API is unavailable, the Bot sends the photo to manual review instead of auto-approving it.

Name moderation defaults to `openai/gpt-oss-safeguard-20b` and can be changed with `GROQ_NAME_MODERATION_MODEL`. Groq lists this model as Preview too. If the model is unavailable or the API is rate-limited, uncertain names go to manual review rather than being automatically approved.
