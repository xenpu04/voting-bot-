# ZEVIX v0.3.6 security model and known boundaries

## Security goal

Reduce the chance and impact of unauthorized access, cross-tenant data exposure, account takeover, resource exhaustion and unsafe deployment. No software can be guaranteed unhackable or impossible to bypass. ZEVIX must be operated with defense-in-depth, monitoring, incident response and recovery.

## Trust boundaries

1. **Cloudflare edge:** public traffic enters through Cloudflare. Production requires a named Tunnel, managed WAF rules, bot controls where appropriate, rate limits and an origin policy that prevents direct-origin bypass.
2. **Tunnel/origin:** ZEVIX binds to `127.0.0.1:8000`; port 8000 must not be publicly exposed. Cloudflare Quick Tunnel is temporary/test-only.
3. **Control plane:** handles identities, sessions, tenant records, audit and service orchestration. It must never execute untrusted customer code.
4. **Compute/build plane:** not configured in v0.3.6. A production implementation must use isolated workers/VMs with no shared Docker socket, no control-plane credentials, resource quotas, filesystem/network restrictions and short-lived job credentials.
5. **Customer tenant boundary:** database/API access is tenant-scoped. Production must additionally test object-level authorization, provider resource IDs, storage buckets, networks and backups for cross-tenant access.
6. **External providers:** Google identity, cloud compute, object storage, DNS/certificates and merchant settlement require separate accounts, least-privilege credentials and documented vendor support.

## Implemented controls

- Verified Google ID token: RSA/JWKS signature, issuer, audience, expiry, issued-at, nonce and `email_verified`; only Gmail email addresses accepted.
- Owner privilege tied to a root-only allowlist file, not front-end email comparison. A removed owner is demoted and all sessions revoked on the next authenticated request.
- Server-side session lookup; opaque random session token stored as SHA-256 digest; HttpOnly, Secure and SameSite=Lax cookie; session expiry/revocation.
- Mutating browser endpoints require same-origin check and session-bound CSRF token.
- Tenant/workspace-scoped queries and membership role checks; owner-only global routes.
- Hashed one-time email-bound team invitations; one-use codes and expiry; role changes/removals revoke relevant workspace sessions and API keys.
- Customer account suspension revokes sessions and API keys.
- API keys are displayed once, stored as digests, scoped read-only, bounded expiry and checked against active paid entitlement on every request.
- Payment reference duplication blocked; payment review does not create entitlement.
- Request body caps, input length validation and in-process rate limiting with hashed/canonical client address identifiers.
- Exact OAuth route/method allowlist; unknown OAuth/platform routes fail closed; MCP `tools/call` requires a valid resource-bound OAuth token.
- Shell execution uses argument arrays and `shell=False`; narrow command allowlist; changes require one-time approvals.
- File edits are restricted to allowlisted roots; symlinks/path traversal and secret-bearing files are blocked; approval/diff required.
- Public status is intentionally minimal and omits customer identifiers and origin addresses.
- Audit HMAC chain and signed checkpoints detect local DB row changes, pruned-prefix tampering, orphan rows and partial-chain corruption while the root-owned signing key remains secret; legacy backfill refuses partially populated chains. No raw request content, raw IP or credential is intentionally logged.
- Local database export encrypted with AES-GCM; file download uses no-store headers.
- Provider adapters refuse actions when provider credentials/infrastructure are not configured.

## Production security requirements still outstanding

- Independent security review/penetration test and remediation.
- Stable named Cloudflare Tunnel, WAF managed rules, custom rules, bot/rate policies, origin lock-down and provider-level network DDoS protection.
- Multi-instance shared rate-limit store (current application rate limiting is in-memory/per-process).
- Production external database with backups, encryption, access control, migration tests and tenant isolation review.
- External KMS or HSM-backed key management and rotation; current platform data and OAuth signing keys are root-only local files.
- External immutable audit sink/SIEM; a root compromise can alter the local DB and signing key.
- Isolated customer build/runtime workers; sandboxing alone is not enough without separate identity, kernel/network and storage isolation.
- Per-tenant network policy, egress controls, domain routing and secret injection in a separate compute plane.
- Signed provider/payment webhooks, idempotency and verified settlement; email alerts are not payment proof.
- Off-site encrypted backups, separate credentials, recovery-point/recovery-time objectives and periodic restore drills.
- Redundant control-plane hosts, external database and shared key custody before claiming high availability.

## DDoS and IP privacy

Cloudflare Tunnel reduces origin exposure by using an outbound tunnel and avoiding a directly reachable public inbound service port. It does not, by itself, configure the account's WAF, bot rules, advanced rate limiting, provider network protections or disaster recovery. A user-created public hosted project may itself have a reachable address; if using customer-facing services, front them through a properly configured proxy/load balancer and do not expose management/origin endpoints.

Application rate limits are supplementary and not distributed across multiple processes. In production, combine edge protection, provider network protection, per-account quotas, request budgets, connection/time limits, upload size limits, abuse reporting and incident response.

## Installation/upgrade safety

The installer verifies required package files, installs dependencies into a staging venv, copies required runtime secrets to a disposable preflight state and imports the full application before stopping the current server. It creates a code-only rollback archive before the switch. If the new startup fails after cutover, it attempts to restore the previous code/venv and restart it. Configuration, owner token, OAuth secret, Google files and the platform database are preserved and are not packaged into the ZIP.

This is a best-effort single-host rollback, not a replacement for an external backup. Do not delete the rollback archive until the upgraded service has passed live checks.
