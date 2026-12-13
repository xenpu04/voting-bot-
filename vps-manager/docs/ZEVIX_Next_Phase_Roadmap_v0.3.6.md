# ZEVIX — Next Implementation Phase Roadmap

**Baseline:** v0.3.5 owner/admin preview and existing single-container ZEVIX MCP bridge  
**Scope approved by owner:** all 12 requested feature groups (hosting, deployment, domains, secrets, databases/storage, staging/rollback, quotas, Google login, admin/team, notifications/status, FamPay/FamApp workflow, independent VPS provisioning).

## Important current-state boundary

The current ₹100 seller-provided environment is a restricted Docker container, not a hypervisor or cloud-provider control plane. It can host the initial ZEVIX control-plane prototype, but it cannot safely create isolated customer VMs by itself. Production customer hosting requires a separate compute provider account/API or a controlled hypervisor fleet. Do not expose customer workloads on the control-plane container.

This is a plan/specification, not a claim that Google sign-in, payments, tenant isolation, provisioning, or public customer hosting already work.

## Product roles and access rules

- Anonymous visitor: public marketing, product status, public plans, documentation; no customer data.
- Signed-in customer with no active entitlement: own profile, plan comparison, help/status pages, invoices/payment notices; cannot create, deploy, start, stop, or inspect paid resources.
- Active customer: only resources belonging to their tenant; allowed actions depend on subscription entitlements and per-plan quotas.
- Support: restricted support views; no secret disclosure and no unrestricted customer impersonation.
- Operations: infrastructure diagnostics and deployment support, with scoped permissions and audited actions.
- Owner admin: owner-only administration, provider configuration, plans, subscriptions, security settings, audit events, and team roles.

Owner bootstrap rule: only a server-side allowlist entry for the verified Google identity the operator-configured verified Gmail can receive the owner role. Email must come from a verified Google ID token; also store/use Google's stable `sub` identifier. Never grant admin based on a browser-supplied email string. Require MFA/step-up authentication for owner-sensitive actions. Keep owner identifiers and allowlists out of public HTML and client bundles.

## Proposed architecture

1. **Control plane:** web dashboard + API, auth/session layer, tenant-aware application services, audit service, metering, billing ledger, notification dispatcher, deployment orchestrator, provider adapters.
2. **Control-plane database:** managed PostgreSQL for users, tenants, memberships, projects, services, deployments, domains, environments, secret references, volumes/databases, plan entitlements, payment events, invoices, usage records and audit events. Enforce tenant scoping in service layer and preferably database row-level policies as defence in depth.
3. **Secret storage:** KMS-backed encryption or a managed secrets vault; never store plaintext secrets in the normal application tables, logs, frontend, ZIP artifacts or Git.
4. **Build plane:** ephemeral isolated build workers, strict CPU/RAM/time/disk/network quotas, non-root execution, no host socket, no shared Docker socket, no broad control-plane credentials. Inspect ZIPs for traversal, symlinks, decompression bombs and size/file-count limits before extracting.
5. **Runtime plane:** separate customer services/VMs in provider-managed or owned compute infrastructure; per-tenant network boundaries, firewall policy, resource limits, health checks and persistent volumes.
6. **Edge:** Cloudflare DNS/Tunnel/WAF/rate limits where suitable; origin access restricted to the trusted edge/provider network. Keep admin/control-plane routes separate from customer workload routes.
7. **Provider adapters:** a provider-neutral interface for create/list/resize/reboot/stop/delete server, networks, firewall rules, volumes, images and events. Start with a mock provider in tests; add one real provider only after an adult-managed account and API access are available.

## Delivery phases and gates

### Phase 0 — Baseline and safety freeze
- Tag/backup the current v0.3.5 state; record hashes and rollback instructions.
- Verify current v0.3.5 scripts, OAuth middleware, dashboard endpoints, installer, CSP, path checks, audit logging and log redaction against actual source.
- Separate control plane from the current Docker-hosted demo. No customer workload or customer secret enters this host.
- Gate: reproducible build, unit/integration suite, known limitations documented.

### Phase 1 — Identity, tenancy and authorization foundation
- Google Identity Services/OIDC login; verify signature, issuer, audience, expiry, nonce/CSRF and email_verified server-side.
- Use Google `sub` as the immutable external identity key; email is an attribute, not the primary identity key.
- Owner allowlist for the operator-configured verified Gmail, configured server-side; add MFA/step-up for sensitive owner actions.
- Secure server sessions: HttpOnly, Secure, SameSite cookies, rotation, expiry, logout/revocation, CSRF protection and login rate limits.
- Tenant model and roles: owner, operations, support, customer; every endpoint checks tenant ownership and object-level permissions server-side.
- Default free account is read-only and can view public plans/status. Deny resource mutation unless a verified active entitlement exists.
- Gate: tests prove cross-tenant IDs, forged role fields, unverified emails and expired sessions are denied.

### Phase 2 — Hosting and deployment engine
- Project types: static site, web service/API, background worker, scheduled job, and private/internal service.
- Source methods: GitHub repository and ZIP upload. Validate repository allowlists where needed; limit archive size, file count, compression ratio and paths; never execute upload-time scripts in the control plane.
- Build detection: Dockerfile or supported buildpacks/templates for Node.js, Python, PHP, Go, Java and static assets. Additional runtimes only after testing resource costs and supported versions.
- Build logs and runtime logs with secret/IP redaction; deployment IDs, timestamps, health status and failure reasons.
- Staging/preview environment, health-check gate, controlled promotion to production, immutable deployment artifacts and rollback to last healthy revision.
- Gate: test projects in every runtime, failed-build preservation, rollback, malicious ZIP corpus and resource-exhaustion cases.

### Phase 3 — Configuration, domains, data and storage
- Per-service environment variables; secret values write-only after save and masked thereafter. Encrypt at rest and never emit into logs/build output.
- Custom domains: ownership verification, DNS instructions, certificate issuance/renewal, HTTPS redirect and renewal failure alerts.
- Managed database integration and persistent volumes. Database credentials are generated/stored as secrets; backups encrypted, retention-controlled and restore-tested.
- Gate: domain takeover tests, secret exposure tests, volume persistence across redeploy, database backup/restore drills.

### Phase 4 — Plans, metering and subscription entitlements
- Plan catalog with CPU, memory, storage, bandwidth, build minutes, services, domains, backup retention and support limits.
- Usage metering from provider/runtime metrics; quotas enforced server-side, not from UI values.
- Subscription ledger with states: pending, active, past_due, paused, cancelled, expired, refunded/disputed; idempotent event processing.
- No free customer can create or deploy resources. Paid customers cannot exceed plan quotas without an explicit upgrade/approval.
- Gate: concurrency, duplicate event, replay, delayed notification and refund/dispute tests.

### Phase 5 — FamApp/FamPay payment-notice workflow
- Public first-party material identifies FamApp by Trio (formerly FamPay) as a UPI/wallet/card consumer payments product. Public docs reviewed here did not establish a supported merchant checkout API or signed payment webhook for this use case.
- Therefore initial integration is **notice + manual reconciliation only**: order/reference created, customer submits reference, an authorized adult operator checks the actual official transaction record, records verified/failed/refunded status, and only a verified payment can alter entitlement.
- Email notifications may create a pending review item only. Email alone must never activate paid hosting.
- Do not scrape mailbox passwords, automate consumer-app login, or ask the customer to send payment PIN/OTP. Use official OAuth mailbox access only if separately approved and supported, read-only and scoped to payment notices.
- Before public paid checkout: obtain confirmation from FamApp/Trio about permitted merchant/business receiving arrangements, supported integration, settlement and dispute handling. Eligible adult/guardian/business owner handles merchant and legal account responsibilities.
- Gate: verified transaction evidence, idempotent reconciliation, audit trail, refund/chargeback handling and no false activation on forged emails.

### Phase 6 — Independent compute provisioning
- Current Docker container cannot provision secure independent customer VMs on its own.
- Implement provider adapter contract and mocked provider tests first.
- Choose first real provider only after the account owner/guardian selects a provider, reviews pricing/regions/quotas/terms and supplies credentials directly through a secure server-side secret configuration channel (never chat).
- Provision each customer's VM/network/storage with tenant tags, firewall defaults, quotas, lifecycle state and cost guardrails. Maintain idempotency keys and compensation/cleanup on partial failures.
- Gate: isolation tests, network segmentation tests, resource/cost ceilings, delete/restore drills, provider API failure/retry tests.

### Phase 7 — Admin, support, notifications and operations
- Admin: user/customer lookup, tenant status, projects/services, deployments, usage, plans, payment reconciliation, provider capacity, incidents, feature flags, maintenance mode and audit logs.
- Team roles with least privilege and time-limited elevation; no silent impersonation; support actions require reason and audit record.
- Customer notifications: deployment success/failure, quota warnings, renewal/payment review, certificate expiry and incident updates.
- Public status page with service components, incidents and maintenance windows; no customer IPs, internal hostnames, tokens or infrastructure secrets.
- Gate: role matrix tests, audit completeness, notification retry/deduplication and status-page data-leak tests.

### Phase 8 — Security, reliability and launch readiness
- Threat model covering OWASP API risks: BOLA/IDOR, broken authentication, property/function authorization, resource exhaustion, sensitive business flows, SSRF, security misconfiguration, inventory and unsafe third-party API consumption.
- Rate limiting per IP, account, tenant and expensive operation; edge WAF/DDoS controls; upload/build isolation; SSRF egress controls; request/body/time limits.
- Security headers, CSP, HSTS, cookie hardening, dependency/SBOM checks, patch policy, secrets rotation, encrypted backups, disaster recovery and least-privilege provider keys.
- Independent security review/penetration test before accepting real customers or payments. No claim of 100% unbypassable or DDoS-proof.
- Gate: documented acceptance results, restore drill, incident response, monitoring and adult-managed legal/payment/cloud operations.

## Admin navigation target

1. Overview
2. Customers & Teams
3. Projects & Services
4. Deployments & Build Logs
5. Runtime Logs
6. Domains & TLS
7. Databases & Volumes
8. Environment & Secrets
9. Plans & Entitlements
10. Payment Reconciliation
11. Provider Capacity & Provisioning
12. Usage & Cost Analytics
13. Backups & Restore
14. Uptime & Status Page
15. Incidents & Support
16. Audit & Security Events
17. Integrations & Webhooks
18. Settings & Feature Flags

## Initial acceptance scenarios

- Verified Google identity can create a customer account; unverified/invalid tokens cannot.
- Only the exact verified owner identity receives owner privileges; changing an email in browser requests cannot elevate permissions.
- Customer A cannot read or modify Customer B's service, deployment, volume, domain, environment secret, usage or invoice by changing IDs.
- Logged-out and free users cannot invoke deploy/provision/resize/terminal/secret APIs.
- Subscription status is server-derived; front-end changes cannot grant entitlements.
- Replayed or forged payment notice/webhook does not activate hosting.
- ZIP traversal, symlink, zip bomb, oversized input and malicious build steps are rejected or isolated.
- Build failures never overwrite the last healthy deployment; rollback restores the chosen artifact/config safely.
- Secrets never appear in HTML, JS bundles, logs, errors, previews, build output or audit trails.
- Customer-facing pages/status page do not expose another customer's data, internal IPs, origin addresses, private hostnames, tokens or provider credentials.
- Provider API failures cannot create untracked orphan VMs or exceed configured spend/resource ceilings.
- Backup and restore are tested with real data, including recovery-time evidence.

## Immediate next implementation task

**Task ZVX-036: Multi-tenant identity and authorization foundation.** Build the database schema, Google sign-in verification, owner allowlist, session management, role model and tenant-scoped API dependency first. Do not add live payment or compute-provider credentials yet. Use mocked provider/payment adapters until their account and integration contracts are verified.

## Decisions already approved

All 12 feature groups are approved by the user. Approval of product scope is not approval to spend money, create merchant/provider accounts, enter contracts, or deploy public customer workloads. Those require separate adult-supervised account decisions and explicit release approval.
