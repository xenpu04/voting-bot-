# ZEVIX performance, scalability and editor setup

## Improvements implemented on the reliability branch

- Telegram updates are processed with bounded concurrency. Default: 16 simultaneous updates; configurable from 1 to 64.
- Each Telegram user's updates are serialized to preserve per-user wizard, photo and payment-proof state. Different users can run in parallel.
- The incoming update queue is bounded (default 256; configurable from 64 to 4,096) to prevent unbounded RAM growth.
- Common vote, participant and ownership lookups use in-memory scalar indexes. Non-indexed queries keep a compatible scan fallback.
- Telegram audit mirroring uses a bounded 2,000-record queue. When Telegram is behind, skipped mirrors are counted and storage health becomes DEGRADED; local snapshots remain the authoritative record store.
- Snapshot serialization and fsync run off the asyncio event loop.
- Moderation and membership callbacks are acknowledged before slow network/storage work.
- Main Owner manual-review alerts now include Approve/Reject controls; shared review cards keep identity masked.
- Cutover startup can be blocked when active giveaways are missing or do not match the explicitly configured expected count.
- VS Code/Pylance and Pyright have all three independent application source roots configured.

## Capacity boundary

These changes remove several known causes of stalls, but they do NOT guarantee 1,000,000 or 10,000,000 simultaneous votes.

The Bot still keeps the authoritative record index in process memory and serializes a full JSON snapshot after each state mutation. Snapshot serialization no longer blocks the asyncio event loop, but CPU and I/O work still grows with the total number of records. A single small VPS cannot provide unlimited throughput.

Telegram API calls such as membership verification, channel-message edits, notifications, moderation posts and storage-chat mirrors have independent provider limits and network latency. More application concurrency cannot make remote services unlimited. Concurrency is deliberately bounded to preserve responsiveness rather than spawning unbounded tasks.

For genuinely high-volume use, the next architecture step is a transactional PostgreSQL-backed vote/participant store with database-enforced unique constraints, connection pooling, atomic vote counters, batched writes and a durable asynchronous outbox. Telegram storage chat should remain a human-readable audit mirror, not the primary transactional database. Multiple bot replicas must share the same database and must not poll the same Bot token.

## Load-test gate before production

Use a separate test bot and disposable database. Test distinct users, repeat votes, multiple contestants, membership-verification latency, Creator outage/recovery, audit-queue backpressure, restarts under load and recovery. Record exact vote totals, duplicate rejection, p50/p95/p99 callback latency, CPU/RAM, HTTP connection-pool saturation, Telegram RetryAfter responses, storage health and Creator outbox backlog.

Do not claim ten-million concurrent capacity until a PostgreSQL-backed release has passed a documented benchmark on infrastructure provisioned for that load. Ten million synthetic database rows are not equivalent to ten million simultaneous Telegram users.

## Editor diagnostics

The repository contains three Python applications with separate import roots. Root .vscode/settings.json and pyrightconfig.json add bot/, creator/ and vps-manager/ to analysis paths. Install each application's development requirements into the Python interpreter selected by VS Code (see the root README). Import-path settings cannot install missing third-party packages or suppress genuine code errors.
