# Re-upload reconciliation — 14 December 2026

This note records the re-uploaded archive review for the Bot repository.

## Canonical application source

The 1 December 2026 integrated Bot + Creator release is the canonical source. Its manifest was checked against every included file size and SHA-256 hash. The Bot and Creator directories in this repository are the maintained application source; older copies must not replace files from this integrated release.

## Patch decisions

- The older Bot/VPS operations archive is an earlier base and is not overlaid on the integrated source.
- The Voting Details patch contains older entrypoint/host-handler variants; the integrated versions include later voting, membership, Creator-sync, rate-limit and privacy changes.
- The older Creator MVP is superseded by the integrated Creator application.
- Test-suite and moderation patches were compared against the newer integrated tests. Stale tests are not allowed to force a regression in the later review/privacy workflow.
- The Groq/name-moderation upgrade's behavior is already represented in the integrated service code. Additional targeted regression tests were reviewed separately.

## Separate VPS Manager bundle

`ZEVIX_COMPLETE_BUNDLE_v0.3.6` is a separate VPS management application, not a Telegram voting-bot dependency. It should be maintained in its own repository or service directory with its own credentials, runtime and deployment review. It is deliberately not executed by the Bot's Railway service.

## Secret handling

The uploaded backup-key file is a secret and is not source code. It must remain outside Git. Configure `BACKUP_ENCRYPTION_KEY` only in the deployment environment / server secret store. Do not commit real `.env` files, API keys, OAuth secrets, private keys, databases or runtime backups.

## Verification boundary

The source import is not equivalent to a live production test. The Bot must still be checked in a dedicated test Telegram bot, private test channel and isolated storage before any production migration. Creator signed-launch-data validation and deployment environment settings must also be tested in the target environment.
