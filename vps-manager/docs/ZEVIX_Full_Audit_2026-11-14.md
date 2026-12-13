# ZEVIX Cloud / VPS Manager — Code & Readiness Audit

**Audit date:** 14 November 2026  
**Reviewed artifacts:** user-uploaded `ZEVIX_VPS_Server_v0.3.1.zip`; assistant-generated `ZEVIX_VPS_Server_v0.3.3.zip` and its dashboard/OAuth files.  
**Important:** This is a static source review plus syntax/package checks, not a penetration test or a live review of the VPS. The user-uploaded source package is v0.3.1. The v0.3.3 package is a later build artifact and must not be assumed installed on the VPS unless the user uploads and installs it.

## Executive finding

**Not ready for public paid multi-customer hosting.** The current code is a private, single-admin VPS diagnostics/management bridge with a dashboard preview. It does not currently implement a public SaaS tenancy model, Google customer authentication, subscription billing, or independent VM provisioning.

Do not accept customer money or expose the current root-level MCP administration bridge to customers.

## What is present and useful

- The MCP bridge is configured to bind to `127.0.0.1:8000`; Cloudflare Tunnel provides the public HTTPS path, rather than opening port 8000 directly.
- The installer verifies the Cloudflare `cloudflared` package SHA-256 digest before installation.
- Shell execution uses `shell=False`, a command allowlist, and one-time approvals for mutations.
- File reads/writes use allowlisted roots; common secret locations and private-key file types are blocked.
- The legacy dashboard API requires a bearer token; the frontend keeps it in a JavaScript variable for that page session and does not write it to localStorage/sessionStorage.
- GitHub webhook handling checks an HMAC signature and limits request size.
- Backup functionality has size/file-count bounds and excludes several common secret locations; it does not cover live database contents.

## Findings

| Severity | Finding | Evidence / impact | Required fix |
|---|---|---|---|
| Critical | No tenant isolation | The management bridge is designed for one owner/admin. MCP OAuth access tokens use one fixed `sub` (`zevix-admin`); there are no customer IDs, tenant IDs, per-customer tool permissions, or resource ownership checks. | Keep MCP private to the owner. Build a separate customer application/API with server-side role and tenant checks. Never give customer sessions the MCP admin token. |
| Critical | No real Google sign-in | In v0.3.3, the Google button is disabled and its handler only shows a “not configured” notice. There is no Google OIDC client, callback, verified ID-token processing, or customer session store. | Add Google Authorization Code / OpenID Connect on the server. Verify token signature, issuer, audience, expiry, `email_verified`, and use Google `sub` as the immutable account key. |
| Critical | No subscription billing | Plan cards are sample content; checkout buttons are disabled. There is no payment API client, signed webhook handler, invoice/subscription state store, refunds or cancellation workflow. | Integrate a merchant-owned payment account. Activate paid entitlements only after server-side signature/webhook verification and idempotent event processing. |
| Critical | No VPS provisioning | The Create VPS modal is explicitly a preview and the provision button is disabled. The connected environment is a Docker container, not a hypervisor. | Connect an authorized cloud-provider API or a separately managed hypervisor fleet. Do not attempt VM creation from the existing container. |
| High | Admin Gmail rule absent | No code maps the operator-configured verified Gmail to an admin role. The current dashboard uses a private bearer token; the MCP consent page uses a shared VPS login secret, not Google identity. | Enforce exact admin email comparison server-side only after Google token verification and `email_verified=true`. Never trust an email sent by browser JavaScript. |
| High | Shared owner-level bridge | The current MCP tool scope is a single `mcp:tools` scope for the admin bridge. It is not a customer authorization model. | Separate owner/admin operations from customer account, billing, and tenant-scoped instance APIs. |
| High | Quick Tunnel is temporary | The `trycloudflare.com` hostname may change when the tunnel restarts. OAuth providers require exact redirect URI configuration, so an unstable hostname makes production identity setup brittle. | Use a domain controlled by the service owner and a named Cloudflare Tunnel before enabling real login/payment callbacks. |
| Medium | No configured WAF/rate-limit policy in the application package | Cloudflare Tunnel carries traffic through Cloudflare, but this source does not provision Cloudflare WAF/rate-limit rules. The OAuth login-attempt limiter is in-memory and resets on process restart. | Configure Cloudflare managed DDoS defaults, WAF and rate-limit rules; retain application-level limits and abuse monitoring. |
| Medium | Root process is powerful | The MCP server is launched as root inside the container. Existing command/path controls reduce risk but do not remove the impact of a future code flaw. | Keep it private; run customer portal services as an unprivileged user in a separate container/process with a narrow API to provisioning workers. |
| Medium | Inline dashboard scripts | The dashboard CSP allows inline scripts/styles for its single-file layout. Dynamic values are escaped in the current rendering helpers, but a stricter nonce/hash CSP and safer DOM updates are preferable. | Move scripts/styles to static assets or use CSP hashes/nonces; keep context-aware output escaping and security headers. |
| Medium | Customer data lifecycle absent | No customer account database, tenant records, data retention/deletion rules, support audit log, or customer-facing privacy controls exist. | Add a database schema with minimal PII, tenant ownership constraints, audit trail, backup/restore, retention and deletion process. |
| Medium | No production test suite | Syntax/package checks pass, but the package contains no integration suite proving Google login, payment webhook, OAuth linking, provider provisioning, or isolation. | Add unit, integration, concurrency, permission-boundary, webhook replay, and end-to-end tests before launch. |

## Tests run on the v0.3.3 package

- Python compilation for `server.py` and `oauth_auth.py`: **PASS**.
- Shell syntax checks for install/start/stop scripts: **PASS**.
- ZIP integrity check: **PASS**.
- Dashboard JavaScript extracted for syntax review: **PASS** where Node.js was available.
- Frontend does not use `localStorage` or `sessionStorage`: **PASS**.
- Google login: **NOT IMPLEMENTED** (disabled placeholder).
- Subscription checkout: **NOT IMPLEMENTED** (disabled placeholder).
- VM provisioning: **NOT IMPLEMENTED** (disabled placeholder).
- Live Google / payment / cloud-provider verification: **NOT RUN** (credentials and provider account are not available).

A passing syntax check does not mean the application is production-secure or that integrations work.

## Target design before launch

1. **Identity:** Google OIDC Authorization Code flow. Verify Google signatures and claims on the server; accept only verified `@gmail.com` identities if that is the intended allowlist. Store Google `sub`, not email alone, as the immutable user key. Map only the exact verified email the operator-configured verified Gmail to the admin role, on the backend.
2. **Sessions:** opaque random server-side sessions; hashed session IDs in the database; `Secure`, `HttpOnly`, `SameSite=Lax` cookies; CSRF protection on state-changing routes; logout/revocation and expiry.
3. **Free customer role:** login and view plan/catalog/account status only. No deploy, shell, file, backup restore, billing admin, provider API or other customer's data.
4. **Paid customer role:** only after payment status is confirmed by a verified gateway webhook. Enforce plan/quota on every server route. Customers can see only their own instance records and assigned connection information.
5. **Payments:** use hosted checkout/subscriptions from a legitimate merchant account. Verify checkout signatures and webhook HMAC on the server; implement webhook idempotency, payment status reconciliation, cancellation, failed-payment/grace-period handling, invoices/refunds and support process. Never trust a browser success redirect as proof of payment.
6. **Compute:** provider-specific adapter and job queue, separate from the admin MCP server. Keep provider API credentials server-side. Create/delete/rebuild actions must be logged, quota-checked and idempotent. Every instance belongs to exactly one tenant.
7. **Network/privacy:** named Cloudflare Tunnel + owner-controlled domain; do not expose port 8000 or provider admin ports. Use Cloudflare DDoS defaults, WAF and rate limits. Do not expose host/origin IP or other customers' assigned IPs. An actual customer VM's public IP may need to be visible to that customer for SSH/service use.
8. **Data security:** minimize stored personal data; encrypt backups; protect secrets outside the web root; use separate OS users/services; keep dependencies patched; add alerts, logs that avoid secrets and unnecessary client IP retention, and tested recovery.

## Legal and operational prerequisites

- A payment merchant account must belong to an adult/legal business owner. Razorpay's current terms require users of its services to be at least 18 and have legal capacity to enter binding contracts. An adult parent/guardian or other eligible business owner must handle the merchant account, KYC, tax/refund/terms responsibilities.
- A real cloud-provider or hypervisor account/API is required before customer VPS instances can be created. The currently connected Docker container is not a VM host.
- A stable domain and owner-controlled Cloudflare account are required for reliable production OAuth callbacks and tunnel configuration.
- Test-mode payments and a non-production provider project must be used before any live customer launch.

## Source references

- Google server-side ID-token verification: https://developers.google.com/identity/gsi/web/guides/verify-google-id-token
- Google OpenID Connect / redirect URI / state / nonce: https://developers.google.com/identity/openid-connect/openid-connect
- Cloudflare Tunnel: https://developers.cloudflare.com/tunnel/
- Cloudflare origin protection: https://developers.cloudflare.com/fundamentals/security/protect-your-origin-server/
- Cloudflare DDoS protection: https://developers.cloudflare.com/ddos-protection/
- Cloudflare WAF rate limiting: https://developers.cloudflare.com/waf/rate-limiting-rules/
- Razorpay subscription signature verification: https://d6xcmfyh68wv8.cloudfront.net/docs/api/payments/subscriptions/
- Razorpay terms (age/legal capacity): https://razorpay.com/terms/
- Indian Contract Act, Section 11: https://cag.gov.in/uploads/media/Indian-Contract-Act-1872-20200816140128.pdf
