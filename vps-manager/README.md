# ZEVIX VPS MANAGER — v0.3.6 multi-tenant control-plane foundation

ZEVIX v0.3.6 is an **owner-controlled control-plane foundation** for a future hosting platform. It adds verified Google Gmail OIDC login, owner allowlisting, tenant/workspace-scoped account records, role management, support/abuse/privacy workflows, notification records, payment-notice review, read-only API keys, a tamper-evident local audit chain, and fail-closed provider adapters.

It is **not yet a production public hosting business**. The existing seller-provided Docker container is a small control-plane/test host, not a hypervisor. Customer workloads, isolated builders, independent VMs, managed databases, custom domain issuance, merchant settlement and high availability remain disabled until their external providers and security controls are configured and tested.

## Observed primary host constraints

The target VPS previously reported Ubuntu 24.04.5 userland inside Docker, approximately 2 CPU-equivalents and a cgroup memory limit around 954 MiB. These are the observed container limits, not a guarantee of independent VM capacity. Host-visible `free -h`/`df -h` totals must not be sold as customer capacity.

## v0.3.6 delivered foundations

The owner console now includes separate readiness views for build isolation, network/egress, cost/quotas, high availability, disaster recovery, SOC/security, abuse, support, privacy, incidents, payment review and audit integrity. These pages report provider readiness; they do not imply external infrastructure is already live.

- Verified Google OIDC login: RS256 signature, JWKS, issuer, audience, nonce, expiry, verified Gmail address and PKCE authorization-code flow.
- Owner role derived from a root-only `owner-email` allowlist. A fresh install now requires `ZEVIX_OWNER_EMAIL` for the exact verified owner Gmail; no unrelated account is pre-authorized. Existing owner sessions are revoked/demoted immediately if the allowlist no longer matches.
- HttpOnly, Secure, SameSite=Lax session cookies; short-lived sessions; CSRF and exact same-origin checks for mutations.
- Tenant-scoped database records, workspace memberships, one-time hashed email-bound invitations, role changes/removals, suspension and session/key revocation.
- Free accounts are view-only. Project/deployment write actions and paid workloads are disabled.
- Plans are display-only until prices, a permitted merchant arrangement and real compute capacity are configured.
- Payment notices are manually reviewed records. Duplicate transaction references are rejected. A notice, email or manual review **never** activates a paid entitlement in this release.
- API keys are hash-stored, short-lived, read-only scoped and only issuable when an active paid subscription exists. Key use is rechecked against live subscription status.
- Support tickets, admin triage, abuse reports, privacy export/deletion requests, incidents, public status and in-dashboard notifications/announcements.
- HMAC-chained local audit events with signed retention checkpoints, prefix pruning, and a verification endpoint. Partial legacy chains fail closed rather than being silently repaired. This is tamper-evident while the root-owned signing key remains protected; it is not an external immutable log archive.
- Encrypted local SQLite disaster-recovery export. Off-site object storage, external key management and restore drills are not configured.
- Existing owner VPS tools: read-only diagnostics, approval-gated file writes/backups, restricted shell, GitHub source sync and uptime checks.
- OAuth CIMD/private_key_jwt authorization for the existing MCP bridge, with authorization-code + PKCE S256, rotating refresh tokens, resource-bound short-lived access tokens and an exact route allowlist.
- Fail-closed interfaces for cloud compute, isolated build runner, off-site object storage and payment verification. They do not pretend to provision or run anything without a configured provider.

## Deliberately disabled until dependencies exist

| Capability | Why it stays disabled |
|---|---|
| Customer Git/ZIP builds | No isolated remote build runner. Untrusted code must never run on the control-plane. |
| Customer web services, workers and cron jobs | No isolated customer compute plane. |
| Independent VPS/VM creation | No authorized cloud provider API or hypervisor account is configured. |
| Custom domain routing and managed HTTPS | No customer load balancer/proxy, DNS verification or certificate lifecycle provider is configured. |
| PostgreSQL/Redis and persistent volumes | No tenant-isolated database/volume provider is configured. |
| Environment/secrets manager UI | The encrypted schema exists, but no project build/deploy runtime exists to consume secrets safely; CRUD is intentionally not exposed. |
| Quota and cost enforcement | No provider metering or customer workloads are enabled. |
| Automatic FamApp/FamPay payment verification | No verified merchant API or signed merchant webhook was confirmed. Email notifications are not payment proof. |
| Email delivery for notifications, tickets and invitations | No outbound mail provider is configured. Dashboard notifications are in-app only. |
| Off-site backup / disaster recovery | No approved object-storage account, independent encryption key custody or restore target is configured. |
| Tenant network isolation / egress controls | These require the external compute/network provider. They cannot be enforced inside this single Docker container. |
| High availability | Requires another control-plane host, shared external database, shared key management, health-based routing and tested failover. |
| Edge WAF / DDoS policy | Cloudflare account-side WAF, bot and rate-limit policies need explicit production configuration. A Quick Tunnel is not a complete DDoS plan. |

## Installation and upgrade

The package installer is designed to upgrade an existing v0.3.x installation in place. It preserves `/root/.zevix-vps-manager` configuration/database, stages OS/Python dependencies and an application import preflight **before** stopping the current service, takes a code-only rollback archive, and attempts to restore the previous code/venv and restart the old service if the new startup fails.

1. Verify the ZIP SHA-256 using the checksum supplied with this release.
2. Upload `ZEVIX_VPS_Server_v0.3.6.zip` to `/root/` using Termius SFTP.
3. Extract the archive into `/root/zevix-vps-server` only after checksum verification.
4. Run `bash /root/zevix-vps-server/install.sh` as root.
5. Save the printed Quick Tunnel hostname and verify the local health and OAuth discovery checks.

The install script requires Ubuntu, root privileges, outbound internet for apt/pip and Cloudflared download, and `amd64` or `arm64`. Cloudflared is downloaded from the official GitHub release and its published SHA-256 digest is checked before installation. The Python app import/route-registration preflight is run in a temporary venv and disposable state directory before the live server is stopped.

## First-time Google customer login configuration

Google login is separate from the ChatGPT MCP OAuth connection.

1. Use a stable HTTPS hostname for production. The default Cloudflare Quick Tunnel hostname is temporary and may change after restart.
2. Create a Google OAuth **Web application** client in an eligible owner-managed Google Cloud project.
3. Register the exact redirect URI:

   `https://YOUR-STABLE-HOSTNAME/platform/auth/callback`

4. On the VPS, set the Google OAuth client ID and client secret in these root-only files:
   - `/root/.zevix-vps-manager/google-client-id`
   - `/root/.zevix-vps-manager/google-client-secret`
5. Keep each file root-owned and mode `0600`; never paste the client secret into ChatGPT, a support ticket, GitHub or browser JavaScript.
6. Restart ZEVIX and test Google login. The server only accepts verified `@gmail.com` identities. Owner privileges are assigned only when the verified Gmail matches the root-only `owner-email` file.

On a fresh installation, set `ZEVIX_OWNER_EMAIL` in the local shell before running the installer. The value is written to `/root/.zevix-vps-manager/owner-email`; it is not stored in Git. To change it later, edit that file locally on the VPS, keeping root ownership and mode `0600`. An allowlist change immediately invalidates active sessions of a no-longer-authorized owner.

## ChatGPT MCP connection

The MCP bridge uses a separate OAuth consent secret at `/root/.zevix-vps-manager/oauth-login-secret`. ChatGPT connects through OAuth discovery and the owner manually approves on the VPS-hosted consent page. Never paste this secret into the chat. The Plugin Creator configuration is separate from Google customer login; the two authentication systems must not be confused.

## Security boundaries

- MCP binds to `127.0.0.1:8000`; do not expose port 8000 directly.
- Cloudflare Tunnel is outbound from the container. Quick Tunnel is for testing only; use a named tunnel and stable domain before production.
- The bridge never controls a shared Docker socket/daemon, the provider host, sibling tenants or nested virtualization.
- Browser `Origin` requests are accepted only for the exact configured HTTPS public origin; reverse-proxy Host validation remains restricted to the loopback MCP listener. Do not replace these exact allowlists with wildcards.
- Owner shell commands use `shell=False` and a narrow allowlist. Mutations/file writes need exact one-time approval. Permanent blocks are not overridden by approval.
- Dashboard file browsing/writing stays within allowlisted project/Nginx directories and rejects symlinks/path traversal; terminal diagnostics are read-only.
- Logs and audit summaries are bounded and redact common secrets/IP literals. Rate-limit keys use validated/canonical client addresses and store only digests in process memory. Application rate limiting is supplemental; configure edge WAF/rate limits as well.
- Public status responses must not contain customer identifiers, internal addresses or provider credentials.
- Backups are encrypted for the local SQLite export, but a backup on the same VPS is not disaster recovery. Store a separate copy and the decryption key through an approved adult-managed key-custody procedure before relying on it.

## Start / stop

```bash
bash /opt/zevix-vps-manager/start.sh
bash /opt/zevix-vps-manager/stop.sh
```

Container restarts may stop background processes. Run `start.sh` again after restart. The Quick Tunnel hostname can change; reconfigure the ChatGPT MCP connection and Google redirect URI if the hostname changes. For a stable production service, use a named Cloudflare Tunnel and controlled domain.

## Verification

The included `tests/` directory is a local regression suite. Install development test requirements with `pip install -r requirements-dev.txt`, then run:

```bash
PYTHONPATH=. pytest -q -W default
python -m compileall -q .
bash -n install.sh start.sh stop.sh
```

The release test report records exactly which tests ran and which external integrations were not testable without provider credentials/network access. The current local suite is 33 tests; this is not an independent penetration test or a live target-VPS boot verification. Passing local tests is not a penetration test or a production security certification.
