#!/usr/bin/env python3
"""Local-only ZEVIX recovery scanner.

- Uses the account owner controls locally (MTProto); no session, OTP or key is
  sent to this repository or to the ZEVIX bot.
- Reads every message in the chosen storage chat.
- Downloads, hashes and decrypts every .fernet document it finds.
- Parses every STORAGE_RECORD text message.
- Builds one compressed, encrypted import bundle and can send it to the bot.
- Scans the signed-in account's dialogs for the bot's current membership.

Run from this directory. See README.md for exact steps.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import gzip
import hashlib
import json
import os
import re
import sys
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from telethon import TelegramClient, errors, types, utils
from telethon.tl.functions.channels import GetParticipantRequest
from telethon.tl.functions.messages import GetFullChatRequest

TOOL_DIR = Path(__file__).resolve().parent
STATE_DIR = TOOL_DIR / "state"
OUTPUT_DIR = TOOL_DIR / "output"
SOURCE_DIR = OUTPUT_DIR / "source_backups"
BUNDLE_DIR = OUTPUT_DIR / "bundles"
SESSION_PATH = STATE_DIR / "zevix_recovery"
CHUNK_BYTES = 16 * 1024 * 1024
STORAGE_RECORD_MARKER = "STORAGE_RECORD"
BACKUP_SUFFIX = ".fernet"
PART_NAME_RE = re.compile(r"^zevix_bulk_merge_([a-f0-9]{12})\.part(\d{4})-of-(\d{4})$")


def utc_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    return str(value)


def record_payload_from_storage_message(raw_text: str) -> dict[str, Any]:
    """Decode the JSON envelope after the STORAGE_RECORD header."""
    marker_at = raw_text.find(STORAGE_RECORD_MARKER)
    if marker_at < 0:
        raise ValueError("STORAGE_RECORD header not found")
    header_body = raw_text[marker_at + len(STORAGE_RECORD_MARKER):]
    separator = re.search(r"\n\s*\n", header_body)
    if separator is None:
        raise ValueError("STORAGE_RECORD JSON body separator not found")
    header_text = header_body[:separator.start()]
    json_text = header_body[separator.end():].strip()
    payload = json.loads(json_text)
    validate_record_payload(payload)

    header_fields = {}
    for line in header_text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        header_fields[key.strip().upper()] = value.strip()
    checks = {
        "TYPE": str(payload["type"]),
        "ID": str(payload["id"]),
        "VERSION": str(payload["version"]),
    }
    for field, expected in checks.items():
        if field not in header_fields or header_fields[field] != expected:
            raise ValueError(f"STORAGE_RECORD {field} header does not match its JSON payload")
    return payload


def validate_record_payload(payload: Any, expected_id: str | None = None) -> None:
    if not isinstance(payload, dict):
        raise ValueError("record payload is not an object")
    required = {"type", "id", "version", "status", "data"}
    if not required.issubset(payload):
        raise ValueError("record payload is missing required fields")
    if not isinstance(payload["type"], str) or not payload["type"].strip():
        raise ValueError("record type is empty")
    if not isinstance(payload["id"], str) or not payload["id"].strip():
        raise ValueError("record id is empty")
    if expected_id is not None and payload["id"] != str(expected_id):
        raise ValueError("record ID does not match its snapshot key")
    if not isinstance(payload["data"], dict):
        raise ValueError("record data is not an object")
    try:
        int(payload["version"])
        float(payload.get("updated_at", payload.get("created_at", 0)) or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("record version/timestamp is invalid") from exc


def choose_latest_record(
    latest: dict[str, tuple[tuple[int, float, float], dict[str, Any]]],
    payload: dict[str, Any],
    source_timestamp: float,
    *,
    conflict_counter: Counter,
) -> None:
    validate_record_payload(payload)
    record_id = payload["id"]
    score = (
        int(payload["version"]),
        float(payload.get("updated_at", payload.get("created_at", 0)) or 0),
        float(source_timestamp or 0),
    )
    current = latest.get(record_id)
    if current is None:
        latest[record_id] = (score, payload)
        return

    current_score, current_payload = current
    if score == current_score and current_payload != payload:
        conflict_counter["same_version_conflicts"] += 1
        # Deterministic tie-break: keep the first copy in channel-history order.
        return
    if score > current_score:
        latest[record_id] = (score, payload)


def telegram_file_name(message: Any) -> str:
    name = getattr(getattr(message, "file", None), "name", None)
    if name:
        return Path(name).name
    document = getattr(message, "document", None)
    for attribute in getattr(document, "attributes", []) or []:
        filename = getattr(attribute, "file_name", None)
        if filename:
            return Path(filename).name
    return f"unknown_{getattr(message, 'id', 'file')}.fernet"


def participant_status(participant: Any) -> str:
    name = type(participant).__name__
    if name in {"ChannelParticipantAdmin", "ChannelParticipantCreator", "ChatParticipantAdmin", "ChatParticipantCreator"}:
        return "ADMIN"
    if name in {"ChannelParticipant", "ChatParticipant"}:
        return "MEMBER"
    if "Banned" in name or "Left" in name:
        return "REMOVED"
    return "UNKNOWN"


async def check_bot_in_channel(client: TelegramClient, entity: Any, bot_entity: Any) -> str:
    """Read the Bot account's membership in a channel/group visible to this user."""
    try:
        if isinstance(entity, types.Channel):
            response = await client(GetParticipantRequest(channel=entity, participant=bot_entity))
            return participant_status(response.participant)

        if isinstance(entity, types.Chat):
            response = await client(GetFullChatRequest(chat_id=entity.id))
            participants = getattr(getattr(response, "full_chat", None), "participants", None)
            rows = getattr(participants, "participants", None)
            if rows is None:
                return "UNKNOWN"
            for participant in rows:
                participant_user_id = getattr(participant, "user_id", None)
                if participant_user_id is None:
                    participant_user_id = getattr(getattr(participant, "user", None), "id", None)
                if int(participant_user_id or 0) == int(bot_entity.id):
                    return participant_status(participant)
            return "REMOVED"
    except errors.UserNotParticipantError:
        return "REMOVED"
    except errors.FloodWaitError:
        # Channel status is an optional enrichment. A rate-limited chat is
        # UNKNOWN, never a reason to abort the complete backup-history scan.
        return "UNKNOWN"
    except Exception:
        return "UNKNOWN"
    return "UNKNOWN"


async def scan_account_dialogs(
    client: TelegramClient,
    bot_username: str,
    expected_owner_id: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return a full accessible-dialog status report and TRACKED_CHAT records."""
    me = await client.get_me()
    if bool(getattr(me, "bot", False)):
        raise RuntimeError("Sign-in is a bot account. Use your own authorized Telegram user account.")
    if int(me.id) != int(expected_owner_id):
        raise RuntimeError(
            "The signed-in Telegram account does not match the configured ZEVIX main Owner ID. "
            "Stop here and use the correct account; no import bundle was made."
        )

    bot_entity = await client.get_entity(bot_username)
    if not bool(getattr(bot_entity, "bot", False)):
        raise RuntimeError("BOT_USERNAME did not resolve to a Telegram bot account.")

    inventory: list[dict[str, Any]] = []
    tracked_records: list[dict[str, Any]] = []
    now = time.time()
    seen_peer_ids: set[int] = set()
    dialogs_scanned = 0

    async for dialog in client.iter_dialogs():
        entity = dialog.entity
        if not isinstance(entity, (types.Channel, types.Chat)):
            continue
        peer_id = int(utils.get_peer_id(entity))
        if peer_id in seen_peer_ids:
            continue
        seen_peer_ids.add(peer_id)
        dialogs_scanned += 1

        status = await check_bot_in_channel(client, entity, bot_entity)
        if isinstance(entity, types.Channel):
            chat_type = "supergroup" if bool(getattr(entity, "megagroup", False)) else "channel"
        else:
            chat_type = "group"

        title = str(getattr(entity, "title", None) or peer_id)[:160]
        username = getattr(entity, "username", None)
        row = {
            "chat_id": str(peer_id),
            "title": title,
            "username": username,
            "chat_type": chat_type,
            "bot_status": status,
            "bot_is_present": status in {"ADMIN", "MEMBER"},
            "bot_is_admin": status == "ADMIN",
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
        inventory.append(row)

        # Only persist chats where the Bot is confirmed present. The other
        # entries remain in the local report; they must not pollute /admin channels.
        if status in {"ADMIN", "MEMBER"}:
            record_id = "tracked_mtproto_" + hashlib.sha256(str(peer_id).encode()).hexdigest()[:16]
            data = {
                "chat_id": str(peer_id),
                "chat_type": chat_type,
                "title": title,
                "username": username,
                "bot_status": "administrator" if status == "ADMIN" else "member",
                "bot_is_present": True,
                "bot_is_admin": status == "ADMIN",
                "member_count": None,
                "permissions": {},
                "last_observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "source": "authorized_mtproto_dialog_scan",
            }
            tracked_records.append({
                "type": "TRACKED_CHAT",
                "id": record_id,
                "version": 1,
                "status": "active",
                "created_at": now,
                "updated_at": now,
                "data": data,
            })

    return inventory, tracked_records


async def resolve_storage_entity(client: TelegramClient, storage_chat: str) -> Any:
    """Resolve a numeric private channel ID from the signed-in account's dialogs."""
    value = str(storage_chat).strip()
    if value.lstrip("-").isdigit():
        wanted = int(value)
        async for dialog in client.iter_dialogs():
            try:
                if int(utils.get_peer_id(dialog.entity)) == wanted:
                    return dialog.entity
            except Exception:
                continue
        raise RuntimeError(
            "The configured STORAGE_CHAT_ID was not found in this account's Telegram dialogs. "
            "Make sure this account can still open the private storage channel."
        )
    return await client.get_entity(value)


async def scan_storage_history(
    client: TelegramClient,
    storage_chat: str,
    fernet: Fernet,
    source_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Process every .fernet document and STORAGE_RECORD message in chat history."""
    source_dir.mkdir(parents=True, exist_ok=True)
    source_dir.chmod(0o700)
    storage_entity = await resolve_storage_entity(client, storage_chat)

    latest: dict[str, tuple[tuple[int, float, float], dict[str, Any]]] = {}
    snapshot_history: list[dict[str, Any]] = []
    storage_history: list[dict[str, Any]] = []
    backup_inventory: list[dict[str, Any]] = []
    manifest_counts: Counter = Counter()
    parse_errors: list[dict[str, Any]] = []
    history_message_count = 0

    async for message in client.iter_messages(storage_entity, reverse=True, wait_time=1):
        history_message_count += 1
        message_timestamp = message.date.timestamp() if getattr(message, "date", None) else 0.0
        raw_text = getattr(message, "raw_text", None) or ""

        if STORAGE_RECORD_MARKER in raw_text:
            manifest_counts["storage_record_messages"] += 1
            try:
                record = record_payload_from_storage_message(raw_text)
                storage_history.append({
                    "message_id": int(message.id),
                    "date": utc_iso(message.date),
                    "record": record,
                })
                choose_latest_record(latest, record, message_timestamp, conflict_counter=manifest_counts)
            except Exception as exc:
                manifest_counts["storage_record_parse_failures"] += 1
                parse_errors.append({
                    "message_id": int(message.id),
                    "error": type(exc).__name__,
                })

        if not getattr(message, "document", None):
            continue

        filename = telegram_file_name(message)
        if not filename.lower().endswith(BACKUP_SUFFIX):
            continue

        manifest_counts["backup_files_seen"] += 1
        safe_name = Path(filename).name
        local_name = f"{int(message.id)}_{safe_name}"
        local_path = source_dir / local_name
        try:
            downloaded = await message.download_media(file=str(local_path))
            if not downloaded or not local_path.exists():
                raise IOError("Telethon did not save the backup document")
            encrypted = local_path.read_bytes()
            digest = hashlib.sha256(encrypted).hexdigest()
            try:
                clear = fernet.decrypt(encrypted)
            except InvalidToken as exc:
                raise ValueError("Fernet key mismatch or encrypted file is damaged") from exc
            try:
                snapshot = json.loads(clear.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("Decrypted file is not valid UTF-8 JSON") from exc
            records = snapshot.get("records") if isinstance(snapshot, dict) else None
            if not isinstance(records, dict):
                raise ValueError("Decrypted file does not contain a records object")

            valid_in_snapshot = 0
            for record_id, record in records.items():
                validate_record_payload(record, expected_id=str(record_id))
                valid_in_snapshot += 1
                snapshot_history.append({
                    "backup_filename": safe_name,
                    "message_id": int(message.id),
                    "record": record,
                })
                choose_latest_record(latest, record, message_timestamp, conflict_counter=manifest_counts)

            manifest_counts["backup_files_validated"] += 1
            manifest_counts["snapshot_record_versions"] += valid_in_snapshot
            backup_inventory.append({
                "filename": safe_name,
                "message_id": int(message.id),
                "message_date": utc_iso(message.date),
                "bytes": len(encrypted),
                "sha256": digest,
                "records": valid_in_snapshot,
                "status": "DECRYPTED_AND_VALIDATED",
            })
        except Exception as exc:
            manifest_counts["backup_file_failures"] += 1
            backup_inventory.append({
                "filename": safe_name,
                "message_id": int(message.id),
                "message_date": utc_iso(message.date),
                "status": "FAILED",
                "error": type(exc).__name__,
            })

    if manifest_counts["backup_files_seen"] == 0:
        manifest_counts["backup_file_failures"] += 1
        backup_inventory.append({"status": "FAILED", "error": "NO_FERNET_BACKUPS_FOUND"})

    counts = {
        **dict(manifest_counts),
        "history_messages_scanned": history_message_count,
        "backup_files_count": manifest_counts["backup_files_seen"],
        "storage_record_parse_errors": parse_errors,
        "all_sources_complete": (
            manifest_counts["backup_files_seen"] > 0
            and manifest_counts["backup_file_failures"] == 0
            and manifest_counts["storage_record_parse_failures"] == 0
            and manifest_counts["backup_files_validated"] == manifest_counts["backup_files_seen"]
        ),
    }
    latest_records = {record_id: pair[1] for record_id, pair in latest.items()}
    history = {
        "snapshot_record_versions": snapshot_history,
        "storage_record_messages": storage_history,
    }
    return counts | {"backup_files": backup_inventory}, {
        "records": latest_records,
        "history": history,
    }


def make_bulk_bundle(
    scan_manifest: dict[str, Any],
    records: dict[str, Any],
    history: dict[str, Any],
    channel_inventory: list[dict[str, Any]],
    tracked_records: list[dict[str, Any]],
    fernet: Fernet,
) -> tuple[bytes, dict[str, Any]]:
    """Build compact encrypted bundle; records/history are compressed separately."""
    all_records = dict(records)
    for tracked in tracked_records:
        # Current membership observations win over older snapshots.
        all_records[tracked["id"]] = tracked

    records_json = json.dumps(all_records, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    history_json = json.dumps(history, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    records_compressed = gzip.compress(records_json, compresslevel=9, mtime=0)
    history_compressed = gzip.compress(history_json, compresslevel=9, mtime=0)

    membership_counts = Counter(row["bot_status"] for row in channel_inventory)
    manifest = {
        **scan_manifest,
        "all_sources_complete": bool(scan_manifest.get("all_sources_complete")),
        "merged_record_count": len(all_records),
        "history_snapshot_record_versions": len(history.get("snapshot_record_versions", [])),
        "history_storage_record_messages": len(history.get("storage_record_messages", [])),
        "channel_dialogs_scanned": len(channel_inventory),
        "channel_membership_counts": dict(membership_counts),
        "confirmed_bot_present_channels": sum(1 for row in channel_inventory if row["bot_status"] in {"ADMIN", "MEMBER"}),
        "unknown_channel_statuses": membership_counts.get("UNKNOWN", 0),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    payload = {
        "format": "zevix_bulk_merge_v1",
        # The app expands the gzip records blob only after full decryption/validation.
        "records": {},
        "records_gzip_b64": base64.b64encode(records_compressed).decode("ascii"),
        "history_gzip_b64": base64.b64encode(history_compressed).decode("ascii"),
        "channel_inventory": channel_inventory,
        "manifest": manifest,
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    encrypted = fernet.encrypt(raw)
    return encrypted, manifest


async def send_bundle_parts(
    client: TelegramClient,
    bot_entity: Any,
    encrypted_bundle: bytes,
    bundle_path: Path,
) -> list[Path]:
    bundle_id = uuid.uuid4().hex[:12]
    parts: list[Path] = []
    total = max(1, (len(encrypted_bundle) + CHUNK_BYTES - 1) // CHUNK_BYTES)
    for index in range(total):
        start = index * CHUNK_BYTES
        block = encrypted_bundle[start:start + CHUNK_BYTES]
        filename = f"zevix_bulk_merge_{bundle_id}.part{index + 1:04d}-of-{total:04d}"
        part_path = bundle_path.parent / filename
        part_path.write_bytes(block)
        part_path.chmod(0o600)
        parts.append(part_path)

    await client.send_message(
        bot_entity,
        "/admin backup merge",
    )
    await asyncio.sleep(2)
    for index, part in enumerate(parts, start=1):
        await client.send_file(
            bot_entity,
            str(part),
            caption=f"ZEVIX legacy bulk merge bundle · part {index}/{total}",
            force_document=True,
        )
        print(f"Sent bundle part {index}/{total}.")
    return parts


async def run(args: argparse.Namespace) -> int:
    api_id_text = input("Telegram API ID (from my.telegram.org): ").strip()
    api_hash = getpass.getpass("Telegram API hash (hidden): ").strip()
    if not api_id_text.isdigit() or not api_hash:
        raise RuntimeError("Telegram API ID/API hash is missing or invalid.")
    api_id = int(api_id_text)

    fernet = None
    if not args.channels_only:
        encryption_key = getpass.getpass("Original BACKUP_ENCRYPTION_KEY (hidden, never share): ").strip()
        try:
            fernet = Fernet(encryption_key.encode("ascii"))
        except (ValueError, UnicodeEncodeError) as exc:
            raise RuntimeError("The entered backup key is not a valid Fernet key.") from exc
    elif args.send:
        raise RuntimeError("--send cannot be used together with --channels-only.")

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_DIR.chmod(0o700)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.chmod(0o700)

    client = TelegramClient(
        str(SESSION_PATH),
        api_id,
        api_hash,
        request_retries=5,
        connection_retries=5,
        flood_sleep_threshold=60,
        receive_updates=False,
    )
    try:
        await client.start(
            phone=lambda: getpass.getpass("Telegram phone number (hidden): "),
            code_callback=lambda: getpass.getpass("Telegram login code (hidden): "),
            password=lambda: getpass.getpass("Telegram 2FA password (hidden, if enabled): "),
        )
        session_file = Path(str(SESSION_PATH) + ".session")
        if session_file.exists():
            session_file.chmod(0o600)

        me = await client.get_me()
        if bool(getattr(me, "bot", False)):
            raise RuntimeError("This is a bot login. The scanner needs an authorized user account.")
        if int(me.id) != int(args.owner_id):
            raise RuntimeError(
                "Signed-in account does not match --owner-id. No history was exported or uploaded."
            )

        if args.channels_only:
            print("Authorized owner account confirmed. Checking current Bot membership in accessible channels/groups…")
            channel_inventory, _tracked_records = await scan_account_dialogs(
                client, args.bot_username, args.owner_id
            )
            inventory_path = OUTPUT_DIR / "channel_inventory.json"
            inventory_path.write_text(
                json.dumps(channel_inventory, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            inventory_path.chmod(0o600)
            membership_counts = Counter(row["bot_status"] for row in channel_inventory)
            print("\nCURRENT CHANNEL INVENTORY")
            print(f"Chats checked: {len(channel_inventory)}")
            for status in ("ADMIN", "MEMBER", "REMOVED", "UNKNOWN"):
                print(f"{status}: {membership_counts.get(status, 0)}")
            print(f"Report: {inventory_path}")
            print("This scan is read-only. No Bot data or giveaway was changed.")
            return 0

        STATE_DIR.mkdir(parents=True, exist_ok=True)
        SOURCE_DIR.mkdir(parents=True, exist_ok=True)
        SOURCE_DIR.chmod(0o700)
        BUNDLE_DIR.mkdir(parents=True, exist_ok=True)
        BUNDLE_DIR.chmod(0o700)

        print("Authorized owner account confirmed. Scanning the configured storage channel history…")
        scan_manifest, scan_data = await scan_storage_history(
            client, args.storage_chat, fernet, SOURCE_DIR
        )
        print(
            "History scan completed: "
            f"{scan_manifest['history_messages_scanned']} messages, "
            f"{scan_manifest['backup_files_seen']} .fernet files, "
            f"{scan_manifest['storage_record_messages']} STORAGE_RECORD messages."
        )

        # Channel discovery is independent from backup decryption. Even when an
        # old file has the wrong key/corrupt contents, the current membership
        # report is still written locally.
        print("Checking the Bot's current membership in channels/groups visible to this account…")
        channel_inventory, tracked_records = await scan_account_dialogs(
            client, args.bot_username, args.owner_id
        )
        inventory_path = OUTPUT_DIR / "channel_inventory.json"
        inventory_path.write_text(
            json.dumps(channel_inventory, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        inventory_path.chmod(0o600)

        preliminary_manifest_path = OUTPUT_DIR / "recovery_manifest.json"
        preliminary_manifest_path.write_text(
            json.dumps(scan_manifest, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        preliminary_manifest_path.chmod(0o600)

        if not scan_manifest["all_sources_complete"]:
            print("INCOMPLETE BACKUP SCAN — no import bundle will be created or sent.")
            print(f"Current channel inventory saved: {inventory_path}")
            print(json.dumps(scan_manifest, ensure_ascii=False, indent=2))
            return 2

        encrypted, final_manifest = make_bulk_bundle(
            scan_manifest,
            scan_data["records"],
            scan_data["history"],
            channel_inventory,
            tracked_records,
            fernet,
        )

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        bundle_path = BUNDLE_DIR / f"zevix_bulk_merge_{stamp}.fernet"
        bundle_path.write_bytes(encrypted)
        bundle_path.chmod(0o600)
        manifest_path = OUTPUT_DIR / "recovery_manifest.json"
        manifest_path.write_text(
            json.dumps(final_manifest, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        manifest_path.chmod(0o600)

        print("\nCOMPLETE LOCAL INVENTORY")
        print(f"Encrypted backup files validated: {final_manifest['backup_files_validated']}")
        print(f"STORAGE_RECORD messages parsed: {final_manifest['storage_record_messages']}")
        print(f"Snapshot record versions preserved in history archive: {final_manifest['snapshot_record_versions']}")
        print(f"Final merged record count: {final_manifest['merged_record_count']}")
        print(f"Bot-present channels/groups: {final_manifest['confirmed_bot_present_channels']}")
        print(f"Bundle size: {len(encrypted):,} bytes ({max(1, (len(encrypted) + CHUNK_BYTES - 1) // CHUNK_BYTES)} upload part(s))")
        print("Session and backup key stayed on this computer.")
        print("Local reports: output/channel_inventory.json and output/recovery_manifest.json")

        if args.send:
            bot_entity = await client.get_entity(args.bot_username)
            parts = await send_bundle_parts(client, bot_entity, encrypted, bundle_path)
            print(f"Sent {len(parts)} part(s) to @{args.bot_username.lstrip('@')}.")
            print("Wait for the Bot's LEGACY BULK MERGE COMPLETE response before deleting local files.")
        else:
            print("Dry run only. Re-run with --send to send the completed bundle to the ZEVIX Bot.")
        return 0
    finally:
        await client.disconnect()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Recover all ZEVIX Telegram backups and storage records locally.")
    parser.add_argument("--storage-chat", help="Numeric STORAGE_CHAT_ID or accessible @channel username; required for full backup recovery.")
    parser.add_argument("--bot-username", default="@zevixvote_bot", help="ZEVIX bot username.")
    parser.add_argument("--owner-id", required=True, type=int, help="Configured ZEVIX main OWNER_ID; used to verify the local Telegram login.")
    parser.add_argument("--channels-only", action="store_true", help="Only discover current Bot membership; no backup key/storage chat is needed.")
    parser.add_argument("--send", action="store_true", help="Send the validated consolidated bundle to the Bot after the full scan.")
    args = parser.parse_args(argv)
    if not args.channels_only and not args.storage_chat:
        parser.error("--storage-chat is required unless --channels-only is used.")
    if args.channels_only and args.send:
        parser.error("--send cannot be used together with --channels-only.")
    return args


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(run(parse_args())))
    except KeyboardInterrupt:
        print("\nStopped. No import was sent unless --send had already started.", file=sys.stderr)
        raise SystemExit(130)
    except Exception as exc:
        print(f"Recovery stopped safely: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
