# Re-upload reconciliation — 14 December 2026

## Integrity and canonical selection

The integrated `ZEVIX-Verified-TestBot-Source-Full` archive contains 152 manifest-listed files. Every listed file was verified against the embedded SHA-256 digest and byte size before import. The manifest itself is also retained in the repository as a record of the upstream archive, not as a checksum of later deployment-hardening edits.

## Patch decisions

- `ZEVIX-Voting-Bot-VPS-Operations-Complete` is an earlier base release and is superseded by the integrated source archive.
- `ZEVIX-Voting-Details-Fix-Patch`: `services/export_service.py` and `utils/formatting.py` are identical to the integrated source. The patch's `main.py` and `handlers/host.py` omit Creator synchronization, per-campaign voting details and later handlers, so they are not overlaid.
- `ZEVIX-Name-Moderation-Groq-Safeguard-Upgrade`: `ai_moderation.py` and `moderation_pipeline.py` are identical to the integrated source. The other patch files are an older behavioral variant: it weakens unknown-membership handling and removes Bot vote deep-link/Creator-sync behavior. They are not overlaid.
- `ZEVIX-Moderation-Final-Fixes-Patch`: service files are identical to the integrated source; its alternative moderation override test describes an older moderation flow and is not substituted.
- `ZEVIX-Test-Suite-Alignment-Patch`: identical tests are retained from the integrated source. Alternative test files that describe a different host wizard / moderation behavior are not substituted.
- `ZEVIX-Creator-Platform-MVP` is an earlier Creator implementation; the integrated Creator app and backend supersede it.
- `ZEVIX_COMPLETE_BUNDLE_v0.3.6` is retained separately under `vps-manager/`. It is not loaded into the Bot or Creator runtime.

## Security treatment

The uploaded `zevix-voting-backup-key.txt` files are private key material and are excluded. No `.env`, production token, owner allowlist, OAuth secret, database, user data or backup is imported. The supplied VPS Manager installer originally seeded a hard-coded owner Gmail on a fresh install; this was changed to fail closed unless the operator explicitly supplies `ZEVIX_OWNER_EMAIL` in the local install environment.

## Verification scope

Creator tests were run with the locally available dependencies. VPS Manager tests were run with its bundled tests. Bot syntax compilation passed locally; the complete Bot suite requires `python-telegram-bot` and its extras, which could not be installed in this sandbox because outbound package DNS was unavailable. CI installs the declared dependencies and provides the definitive Bot result. None of these tests prove live Telegram, Groq, Railway, OAuth or target-VPS behavior.
