# ZEVIX VPS MANAGER changelog

## 0.3.6 — multi-tenant control-plane and security foundation

- Added Google OIDC Gmail-only login with server-side signature/issuer/audience/nonce/expiry checks and PKCE.
- Added owner Gmail allowlist and immediate owner-session demotion/revocation if the allowlist no longer matches.
- Added customer/workspace records, memberships, hashed one-time invitations, role changes/removals, account suspension and revocation paths.
- Added tenant-scoped projects/deployment/domain/data-service/volume records and customer data export.
- Added support, abuse-report, privacy-request, incident and in-dashboard notification workflows.
- Added payment-notice submission/review with duplicate reference rejection; no automatic entitlement activation.
- Added short-lived hash-stored read-only API keys with a paid-entitlement check on every use.
- Added HMAC-chained local audit records, signed retention checkpoints, prefix verification, and tamper/orphan detection. Legacy audit backfill now fails closed on partial/incomplete chains.
- Added encrypted local SQLite export; off-site backup storage and recovery drills remain disabled.
- Added fail-closed compute, build runner, object storage and payment adapters.
- Tightened OAuth exact route allowlist, per-route rate limits, hashed/canonical client IP rate-limit keys, bounded login/assertion/code state, refresh-store size/record caps, strict refresh-record validation and expired-token pruning.
- Bound browser-origin checks to the exact configured HTTPS Cloudflare tunnel origin; reverse-proxy Host remains restricted to the loopback MCP listener.
- Added owner readiness navigation for build isolation, network/egress, cost/quotas and high availability; external dependencies remain explicitly disabled until configured.
- Updated the legacy owner dashboard customer/settings readiness labels to match the v0.3.6 tenant-scoped and verified-Google-identity code foundation.
- Hardened installer preflight to copy the runtime token and OAuth login secret into the disposable test state, so full application import can be checked before the current service is stopped.
- Added route/allowlist parity, configured-origin, admin readiness navigation, immediate owner-allowlist revocation, audit checkpoint/retention/tamper and bounded OAuth refresh-store regression tests.

## 0.3.5 — owner console hardening

- Added dashboard audit, logs, file manager, restricted terminal and security headers.
- Added bounded log retrieval and common secret/IP redaction.
- Added owner approval workflow for file writes and CSP/event-handler hardening.

## 0.3.4 — owner dashboard preview

- Added the redesigned admin/customer control-panel interface and dashboard sections.
- Connected only safe, owner-authenticated dashboard functions; unavailable external integrations were marked as not configured.
