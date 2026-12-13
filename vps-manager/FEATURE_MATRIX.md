# ZEVIX v0.3.6 feature matrix

Status meanings:
- **Implemented — local foundation:** code and automated tests exist; still not necessarily production-ready.
- **Configured only after owner setup:** implementation exists but requires real provider credentials and deployment settings.
- **Disabled — external dependency:** intentionally fails closed until a provider/infrastructure is configured.
- **Not implemented:** no live capability exists yet; UI records/roadmap must not be described as a working service.

| Feature | Status | Notes |
|---|---|---|
| Owner Google Gmail OIDC | Configured only after owner setup | Google Web OAuth client ID/secret and stable redirect URI required. |
| Owner email allowlist | Implemented — local foundation | Operator-configured Gmail in a root-only file; a fresh install requires ZEVIX_OWNER_EMAIL; active owner sessions are demoted/revoked on mismatch. |
| Customer Gmail accounts | Implemented — local foundation | Verified Google identity; server-side session. |
| Tenant/workspace records | Implemented — local foundation | SQL rows scoped by tenant; requires external DB hardening and independent security review before public multi-tenant production. |
| Team invitations and roles | Implemented — local foundation | Hashed one-time code, email-bound, expiry, scoped roles and session revocation. Invitation delivery is manual. |
| Free view-only access | Implemented — local foundation | No project/deploy/provisioning write routes exposed. |
| Admin overview/security/audit | Implemented — local foundation | Local SOC events, incidents, HMAC tamper-evident audit chain and signed retention checkpoints. Not an external immutable archive. |
| Customer support tickets | Implemented — local foundation | Submit and owner status update; no agent reply or outbound email channel. |
| Abuse reports | Implemented — local foundation | Submit and owner triage/status update; not a full automated malware scanner. |
| Privacy export/deletion requests | Implemented — local foundation | Tenant export and reviewed deletion request; actual deletion completion remains manual and legally reviewed. |
| In-app notifications | Implemented — local foundation | User/tenant-scoped notifications and admin announcements. No email/SMS delivery. |
| Public status and incidents | Implemented — local foundation | Public responses omit customer/tenant identifiers. |
| FamApp/FamPay payment notice | Implemented — manual workflow | No verified merchant API/webhook available in this package; email/reference is not proof. No entitlement auto-activation. |
| Plans/prices/checkout | Disabled — external dependency | Prices inactive/unset; no real checkout. |
| API key manager | Implemented — local foundation | Hash-stored, short-lived, read-only scopes, paid entitlement checked on every request. Paid plans are inactive by default. |
| Read-only server MCP tools | Implemented — local foundation | Separate ChatGPT OAuth connection; no write scope expansion. |
| Owner file manager/terminal/logs | Implemented — local foundation | Allowlisted paths, bounded read-only terminal/logs, approval-gated file mutations. |
| Backup and local encrypted DR export | Implemented — limited | Existing website backup and encrypted local SQLite export; off-site object storage and restore drills absent. |
| Security Operations Center | Implemented — local foundation | Security event feed, audit, account suspension and incidents; no external SIEM. |
| Abuse prevention | Implemented — limited | Request limits, input validation, signed webhook checks and abuse triage; no automated customer malware scanning. |
| Build isolation | Disabled — external dependency | No isolated worker; customer source code is never executed on the control-plane. |
| Multi-language hosting | Not implemented | Runtime labels/records are not proof of a real build/deploy runner. |
| GitHub source sync | Implemented — limited | Existing owner tool supports approved source sync for public GitHub repositories; it does not execute build scripts, install dependencies or restart services. |
| Customer ZIP deployment | Disabled — external dependency | Must wait for safe upload scanning and isolated remote build workers. |
| Custom domain and HTTPS | Disabled — external dependency | No customer load balancer/DNS verification/ACME integration. |
| Environment/secrets manager | Not implemented | Schema exists, but no customer secret CRUD/injection API is exposed. |
| PostgreSQL/Redis and persistent volumes | Disabled — external dependency | No tenant-isolated managed service provider configured. |
| Staging/rollback | Not implemented | Database records are not real preview environments or service rollbacks. |
| Usage metering/cost enforcement | Disabled — external dependency | No real provider metrics or billing meters. No customer compute is accepted. |
| Network isolation/egress control | Disabled — external dependency | Needs isolated provider networks/firewall policies. Cannot be achieved inside this single Docker container. |
| Independent VPS/VM provisioning | Disabled — external dependency | No authorized cloud provider API or dedicated hypervisor. |
| High availability/failover | Disabled — external dependency | Current instance is single-node; no external database/shared key custody/redundant compute. |
| Cloudflare WAF/DDoS policies | Configured outside the application | Quick Tunnel alone is not complete production DDoS/WAF configuration; named tunnel, WAF and edge rate limits required. |
| Email notifications | Not implemented | No outbound mail provider configured. |
| External immutable audit storage | Not implemented | Local HMAC chain is tamper-evident while root key remains protected, not immutable against full root compromise. |
