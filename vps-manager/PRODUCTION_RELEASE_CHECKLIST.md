# ZEVIX production release checklist

A release is **not** production-ready until every applicable item is proven with evidence. UI sections, placeholder adapters and green local tests are not equivalent to working services.

## Identity and access

- [ ] Configure stable HTTPS origin and Google Web OAuth client.
- [ ] Add exact `/platform/auth/callback` redirect URI.
- [ ] Configure root-only owner allowlist and Google client secret.
- [ ] Test verified Gmail login, unverified email rejection, non-Gmail rejection, wrong audience/issuer/nonce rejection and owner demotion.
- [ ] Add MFA/step-up authentication for high-risk owner actions.
- [ ] Run tenant/object-level authorization tests against every API and provider object.
- [ ] Confirm account recovery, session revocation and admin invitation lifecycle.

## Compute and deployment

- [ ] Select an adult-managed, authorized cloud provider or dedicated hypervisor.
- [ ] Design separate control-plane and compute-plane credentials.
- [ ] Implement isolated remote build workers; never run customer code on the control plane.
- [ ] Add OCI image allowlists/signature/scanning, untrusted archive validation and resource/time limits.
- [ ] Implement project creation, GitHub/ZIP upload, build log streaming, runtime start/stop/restart and health checks.
- [ ] Add per-tenant CPU, RAM, disk, bandwidth, concurrency and cost quotas.
- [ ] Add staging, immutable deployment artifacts and tested rollback.
- [ ] Verify customer workload cannot reach control-plane secrets, other tenants or provider metadata endpoints.

## Domains, data and secrets

- [ ] Configure DNS verification, ownership challenge, proxy routing and certificate issuance/renewal.
- [ ] Configure tenant-isolated PostgreSQL/Redis and persistent volumes.
- [ ] Implement write-only encrypted secret CRUD, key rotation and safe runtime injection.
- [ ] Test backup/restore for all supported data services and volumes.

## Payments and communications

- [ ] Confirm a permitted merchant integration and signed verification/webhook with the provider. Do not infer payment success from email.
- [ ] Use an eligible adult/business-owned merchant account and complete merchant compliance.
- [ ] Implement idempotency, duplicate-reference prevention, refund handling, webhook signature verification and reconciliation.
- [ ] Configure outbound transactional email and bounce/complaint handling.
- [ ] Test notifications, support responses, account lifecycle messages and incident announcements.

## Security and abuse

- [ ] Configure named Cloudflare Tunnel and stable custom domain.
- [ ] Apply WAF managed rules and reviewed custom rules; configure bot/rate policies and provider network DDoS controls.
- [ ] Ensure no direct alternate origin path or publicly open MCP/management port exists.
- [ ] Use external secrets/KMS and rotate keys; confirm no secret in Git, ZIP, browser bundle, support data or logs.
- [ ] Add distributed rate-limit storage, alerting and abuse controls.
- [ ] Complete independent penetration test, fix findings and re-test.
- [ ] Map API and web controls to OWASP ASVS and OWASP API Security Top 10.
- [ ] Add incident response contacts/runbooks, SOC alerting and immutable external audit storage.

## Reliability and privacy

- [ ] Configure off-site encrypted backup storage with independent credentials.
- [ ] Perform documented restore drills and record recovery time/data loss.
- [ ] Add redundant control-plane hosts and external database; test failover before claiming HA.
- [ ] Confirm data retention, export/deletion workflow and applicable privacy/legal review.
- [ ] Load-test within provider plan limits; monitor capacity and budget.
- [ ] Publish accurate terms, acceptable-use policy, privacy policy, support path, pricing and status page.

## Release decision

- [ ] Local automated tests pass.
- [ ] Runtime startup and OAuth discovery pass on the target VPS.
- [ ] Google login and admin/customer role tests pass on the live stable domain.
- [ ] No high/critical security findings remain.
- [ ] Backup/restore and rollback are demonstrated.
- [ ] Provider and merchant dependencies are genuinely configured.
- [ ] Adult business/account owner has approved payments and cloud spend.
- [ ] A controlled private beta is approved before public launch.
