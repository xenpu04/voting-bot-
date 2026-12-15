# ZEVIX — Safe Code Updates & Live Giveaway Continuity

This runbook is for future Bot + Creator code changes. It preserves the existing Bot identity, persistent runtime volume, giveaway records, participant entries, vote history, channel posts and end times.

## 1. Maintenance mode

In the main Owner's private chat, run:

    /admin maintenance on

Maintenance pauses new giveaway setup and non-essential configuration actions. It does not stop the JobQueue or the existing campaign flows. Existing participants can still open the Bot, pass Force Join checks, finish an already-started entry, vote, view standings, and use supported live host dashboard actions. Auto-end, membership monitoring, name-moderation retries and channel-post moderation continue.

After the release is verified, run:

    /admin maintenance off

The maintenance flag is persisted in Bot storage and remains ON across a restart until the Owner switches it OFF.

## 2. Before changing code

1. Keep the existing Railway Bot service, BotFather token, private storage chat, review channels, and persistent volume mounted at /app/runtime_cache. Do not create a second production Bot service using the same token.
2. Keep Bot replicas at exactly one. This Bot uses Telegram long polling; two pollers sharing one token compete for updates.
3. In the Owner's private chat run /admin backup now. Confirm that the encrypted backup was uploaded to the private Telegram storage chat. Keep BACKUP_ENCRYPTION_KEY unchanged and stored privately.
4. Turn maintenance ON when the update includes Bot-side setup or configuration changes. Existing giveaways remain usable.
5. Make code changes on a feature branch and open a Pull Request. Do not deploy unreviewed changes directly to the production branch.
6. Require every CI job to pass: Bot tests, Creator tests, frontend syntax, both Docker builds, and VPS Manager tests. Green CI verifies code/builds, not live Telegram credentials.

## 3. Deployment order

- If only the Creator Mini App/API changed, deploy Creator only. The Bot remains the authority for joins and votes; a Creator restart must not stop Bot voting.
- If Bot code changed, deploy the Bot after any related Creator API change. Keep one Bot replica and retain the same /app/runtime_cache volume.
- Do not run a second poller, enable a webhook on the central Bot token, attach an empty volume, clear runtime_cache, reset snapshot.json, or restore an older snapshot over a newer one.

## 4. Graceful release checkpoint

On a graceful Bot shutdown, the Bot now:

1. Lets the Telegram polling application and its scheduler stop.
2. Gives the secondary Telegram audit mirror a bounded 15-second drain period. The authoritative local snapshot is written synchronously before the mirror queue is used.
3. Writes runtime_cache/release_state.json containing the exact snapshot SHA-256 and active giveaway IDs.
4. On the next startup, verifies the same snapshot and same active giveaway set before polling begins.
5. Refuses to start polling if the checkpoint exists but the snapshot hash, active giveaway IDs, or ACTIVE state do not match.
6. Consumes the one-shot checkpoint only after verification succeeds and background jobs are registered.

The encrypted snapshot backup remains the recovery route if the volume is lost or corrupted. The release checkpoint is an additional guard, not a replacement for backups.

## 5. After deployment — verify before turning maintenance OFF

- Check startup logs and the Owner DM for the number of records restored and active giveaways resumed.
- When a clean-shutdown checkpoint was present, the logs should say that the previous release checkpoint was verified and show the number of existing giveaways retained.
- Confirm auto-end and background monitoring jobs were registered again.
- Run /admin backup and confirm a recent encrypted backup exists.
- Run /admin overview and /mygiveaways; compare the active campaign count with the pre-deploy inventory.
- Open an existing contestant card and verify its original message/button still opens the same giveaway. Do not publish a replacement card just to repair a deployment.
- Test one live vote and confirm it is recorded once.
- Only after these checks, run /admin maintenance off.

## 6. Rollback

If startup fails the release checkpoint, do not delete the checkpoint, change the expected campaign count, or create replacement giveaways. Keep maintenance ON. Restore the same persistent volume or use a separately verified encrypted backup through the Owner restore process. Roll back to the last known-good commit only when its storage schema is compatible with the current snapshot. Never blindly roll back across a destructive schema migration.

## 7. Downtime and the two-minute target

This release makes a clean restart resume the same existing giveaways without recreating them, provided the same persistent volume survives. It also keeps giveaways logically live while the Bot remains online in maintenance mode.

The Bot currently uses one Telegram long-polling process. While Railway replaces that process, it cannot actively acknowledge a new callback until the new poller starts. Telegram may deliver queued updates after polling returns, but callback acknowledgements, provider delays and hosting startup times are not guaranteed to complete within exactly two minutes. The two-minute figure is an operational target, not a guarantee.

True zero-downtime Bot releases would require a separately designed webhook plus durable update queue/worker cutover, with an isolated migration rehearsal. That architecture is not claimed by this patch.

## 8. Never do these during an update

- Do not change or revoke the production BotFather token.
- Do not run two long-polling processes for the same token.
- Do not wipe, replace, or detach the Bot runtime volume.
- Do not manually edit giveaway IDs, participant records, vote records, channel IDs, message IDs, or end timestamps.
- Do not restore a backup without first preserving the current snapshot and verifying which backup is newer.
- Do not call a deployment complete until startup recovery, existing giveaway links, and one real live vote have been checked.
