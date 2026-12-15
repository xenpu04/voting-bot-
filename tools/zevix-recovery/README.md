# ZEVIX local recovery scanner

This is a **local-only** recovery utility. It uses your own Telegram user account through MTProto to read the private storage channel history, because the Telegram Bot API cannot enumerate old messages in a channel.

It processes:
- Every `.fernet` document found in the selected storage channel.
- Every `STORAGE_RECORD` text message found in that channel.
- Every record version from every successfully decrypted snapshot and storage message.
- The channels/groups visible in your signed-in account's dialogs, checking whether `@zevixvote_bot` is currently an admin, member, removed, or unknown.

It creates a local inventory and one encrypted, compressed import bundle. The user session, OTP, API hash and backup key remain on this computer. The tool never prints or uploads them.

## Important safety rules

1. Run this only on your own computer and your own Telegram account.
2. Do not send the Telegram login code, 2FA password, API hash, session file, `.env`, or `BACKUP_ENCRYPTION_KEY` to anyone.
3. Keep the `state/` folder private. Its `.session` file can keep the account signed in.
4. Keep `output/source_backups/` as the offline copy of the original encrypted backups.
5. Do **not** use `--send` until the ZEVIX bot deployment contains the new `/admin backup merge` command. The current Railway deployment does not have this new command yet.
6. If any backup cannot be downloaded/decrypted/validated, or any `STORAGE_RECORD` message cannot be parsed, the scanner refuses to create/send a migration bundle. It does not silently skip failed sources.

The account scan only sees chats that this account can currently access. Channels the account has already left or cannot open cannot be discovered from this session.

## Windows setup

Use Python 3.10 or newer.

1. Download/clone the repository branch containing this tool.
2. Open PowerShell in `tools/zevix-recovery`.
3. Create and activate a local virtual environment:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

4. From Railway, read the configured `OWNER_ID` and `STORAGE_CHAT_ID` values. Do not paste them into this chat.
5. Run a local read-only scan first:

```powershell
python recover.py --storage-chat YOUR_STORAGE_CHAT_ID --owner-id YOUR_OWNER_ID --bot-username @zevixvote_bot
```

The program asks for the Telegram API ID, API hash, original `BACKUP_ENCRYPTION_KEY`, phone number, login code and 2FA password in the local terminal. The login code and password are masked. Create your Telegram API ID/hash through Telegram's official developer page; do not use somebody else's credentials.

The scan writes:
- `output/recovery_manifest.json` — exact backup/message counts and per-file checksums.
- `output/channel_inventory.json` — current membership status for chats visible to this account.
- `output/source_backups/` — every downloaded original `.fernet` file.
- `output/bundles/` — the encrypted consolidated bundle and transport parts.

Check the manifest. `all_sources_complete` must be `true`, `backup_file_failures` and `storage_record_parse_failures` must both be zero, and the backup count should match the full history you expect.

## Find current channels only (no backup key or bot deployment needed)

To see the Bot's current membership in the channels/groups visible to your signed-in Telegram account, run:

```powershell
python recover.py --channels-only --owner-id YOUR_OWNER_ID --bot-username @zevixvote_bot
```

This mode does not ask for the storage-channel ID or old Fernet key. It only writes `output/channel_inventory.json`; it does not message the Bot or change any giveaway. It can be used before the updated Bot code is deployed.

## Sending the bundle

Only after the updated ZEVIX Bot code has passed CI, been merged to the testing release branch and successfully deployed, run the same command with `--send`:

```powershell
python recover.py --storage-chat YOUR_STORAGE_CHAT_ID --owner-id YOUR_OWNER_ID --bot-username @zevixvote_bot --send
```

The scanner sends `/admin backup merge` and then the encrypted bundle in 16 MiB transport parts to the Bot's private chat. You do not upload 99 individual files. The bot waits until every part has arrived, validates the completed Fernet bundle and its manifest, stores the complete historical version archive, then performs the non-replacing merge.

The import:
- Preserves the current Railway snapshot before changing it.
- Never overwrites records belonging to currently active Railway giveaways.
- Does not add old participants/votes into a current active giveaway.
- Imports old VPS giveaways that were still marked active as ended historical campaigns, so they do not unexpectedly resume.
- Retains every snapshot record version and every parsed `STORAGE_RECORD` message in a compressed archive on the Railway runtime volume.
- Adds account-discovered currently-present bot channels to the Bot's `TRACKED_CHAT` records, so `/admin channels` can report them.

Do not delete local reports, source backups or the session until the Bot replies with **LEGACY BULK MERGE COMPLETE** and you have reviewed the counts.
