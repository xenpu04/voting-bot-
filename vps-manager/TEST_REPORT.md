# ZEVIX VPS MANAGER v0.3.6 — verification report

**Run date:** 2026-11-14  
**Scope:** local unit/integration regression tests, syntax checks, route parity and static HTML policy checks.  
**Important:** this is not a live VPS test, independent penetration test, cloud-provider test or production security certification.

## Automated regression tests

Command:

```bash
PYTHONPATH=. pytest -q -W default
```

Result: **36 passed, 0 failed, 0 warnings**.

Coverage includes:

- Google OIDC RS256 signature, issuer, audience, nonce and Gmail verification behavior.
- Google login failing closed when client credentials are absent.
- Owner role from server-side verified identity and root-only allowlist.
- Immediate revocation/demotion of existing owner sessions when the allowlist no longer matches.
- Customer suspension and session/API-key revocation.
- Unauthenticated access rejection.
- CSRF and origin checks on mutating browser routes.
- Tenant-scoped project reads and notification visibility/read-state.
- Team invitation hash storage, email binding, expiry/single-use and workspace role boundaries.
- Free account cannot enable paid checkout or create paid API keys.
- Read-only API key expiry, paid entitlement check and revocation.
- Duplicate payment reference rejection and no automatic entitlement activation.
- Privacy export tenant scope and reviewed deletion workflow.
- Public status does not disclose tenant/customer identifiers.
- Encrypted local disaster-recovery export.
- Fail-closed provider adapters.
- Abuse report/ticket administration.
- Privacy request cannot be marked deletion-complete without the real deletion procedure.
- OAuth discovery metadata, exact route allowlist and MCP `tools/list` vs `tools/call` gate.
- Announcement/notification tenant scoping.
- Audit HMAC chain tamper detection, signed checkpoint pruning, checkpoint-signature tamper detection, orphan-row detection and partial-chain fail-closed migration.
- Cloudflare client address hashing for application rate-limit keys.
- Exact parity between platform route decorators and OAuth middleware route/method allowlist.
- Exact Cloudflare public-origin allowlist and matching reverse-proxy host-header regression test.
- Owner admin readiness navigation exposes provider, build-isolation, network, cost/quota, high-availability, recovery, security, abuse, support, privacy, incidents and audit sections with disabled dependencies clearly labelled.
- Legacy owner dashboard readiness/customer/settings copy matches the v0.3.6 identity and tenant-scoped foundation status; stale claims that roles and tenant isolation are entirely absent are rejected.
- Installer preflight copies the runtime API token and OAuth login secret into its disposable state.
- OAuth refresh-token storage size, record-count, structure validation and bounded record issuance.

## Static/syntax checks

| Check | Result |
|---|---|
| `python -m compileall -q .` | PASS |
| `bash -n install.sh start.sh stop.sh` | PASS |
| `node --check` on extracted dashboard script | PASS |
| Platform HTML contains no inline event-handler attributes | PASS |
| Platform HTML contains no `localStorage` or `sessionStorage` usage | PASS |
| Owner Gmail address is absent from public platform HTML | PASS |
| Route allowlist parity | PASS |
| Color contrast sample set (five text/background pairs) | WCAG AA PASS |
| ZIP archive integrity and SHA-256 self-verification | PASS after archive creation |

## Runtime verification limitation

The build environment did not have the `mcp` Python package installed and outbound package/DNS access was unavailable, so a full live ASGI startup could not be performed in this build environment. The installer now stages a fresh venv, installs the pinned/runtime requirements, copies the required root-only runtime token and OAuth login secret into a disposable test state, imports the full server and registers routes **before stopping the existing service**. The target VPS installer must pass that preflight and live health/OAuth discovery before the release is considered installed.

## Not tested / unavailable without external accounts

- Real Google OAuth Web Client round-trip and callback domain verification.
- Real ChatGPT OAuth CIMD connection and live MCP tool calls.
- FamApp/FamPay merchant checkout or signed payment verification (not confirmed/available in this build).
- Real compute provider API, independent VM creation/deletion or tenant network isolation.
- Isolated build worker, Git/ZIP customer deployment, domain/DNS/TLS issuance, managed database/volume, environment secret injection.
- Cloudflare account WAF/bot/rate rules, provider network-level DDoS protection or load testing.
- External object storage, immutable external audit archive, off-site restore drill, multi-node HA/failover.
- Independent security audit or penetration test.

A 36/36 local test result means the included tests passed in the development environment. It does not prove that ZEVIX is unhackable, bypass-proof, DDoS-proof or production-ready.
