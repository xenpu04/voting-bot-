"""
handlers/owner.py
/admin — owner-only global control panel (spec 8-9, 69-71, 83-86).
Verified strictly against CONFIG.owner_id (numeric Telegram user id),
never username/display-name/claims.
"""
from __future__ import annotations
import asyncio
import base64
import gzip
import hashlib
import io
import os
import json
import re
import shutil
import tempfile
import time
from pathlib import Path
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import ContextTypes
from telegram.error import Forbidden, BadRequest, RetryAfter, TelegramError
from config import CONFIG
from services.premium_service import PremiumService
from services.analytics import AnalyticsService
from services.audit_service import AuditService
from services.voter_lookup_service import VoterLookupService
from services.channel_inventory import inspect_known_channels
from security.permissions import Permissions
from security.validation import validate_telegram_id
from security.callbacks import decode
from utils.telegram_helpers import safe_edit
from utils.formatting import (
    fmt_time, esc, user_voting_details_text, user_not_found_text,
    invalid_user_id_text, USER_LOOKUP_PAGE_SIZE,
)
from utils.keyboards import (
    user_voting_details_keyboard, user_lookup_start_keyboard, review_buttons,
    owner_panel_keyboard,
)
from utils.helpers import clear_awaiting_states
from utils import premium_emoji
from utils.small_caps import sc
from handlers.community import owner_credit_requests_panel
from handlers.complaints import complaints_admin_cmd


def _owner_button(label: str, callback_data: str) -> InlineKeyboardButton:
    """Premium-icon-aware button for the few Owner controls built locally."""
    icon_id = premium_emoji.icon_id_for(label)
    visible_label = label.split(" ", 1)[1] if icon_id and " " in label else label
    kwargs = {"callback_data": callback_data}
    if icon_id:
        kwargs["icon_custom_emoji_id"] = icon_id
    try:
        return InlineKeyboardButton(sc(visible_label), **kwargs)
    except TypeError:
        return InlineKeyboardButton(sc(label), callback_data=callback_data)


HELP = (
    "👑 <b>ADMIN</b>\n\n"
    "<code>/admin overview</code>\n"
    "<code>/admin storage</code>\n"
    "<code>/admin ai</code>\n"
    "<code>/admin filter view|add &lt;term&gt;|remove &lt;term&gt;</code>\n"
    "<code>/admin moderation</code> — list channel post-scanning status\n"
    "<code>/admin moderation &lt;bootstrap|chat_id|@handle&gt; on|off</code>\n"
    "<code>/admin channels</code> — check live membership in all known chats (main Owner only)\n"
    "<code>/admin giveaways</code> — read-only host/channel ownership audit (main Owner only)\n"
    "<code>/admin giveaways repair</code> — repair only unique exact legacy host/channel links\n"
    "<code>/admin complaints [view|close &lt;id&gt;]</code> — review user complaints (main Owner only)\n"
    "<code>/admin welcomedm [on|off]</code> — toggle private Force-Join welcomes (main Owner only)\n"
    "<code>/admin welcomedm add &lt;@username|chat_id&gt;</code> — attach a channel/group\n"
    "<code>/admin welcomedm remove &lt;@username|chat_id&gt;</code> — detach a welcome target\n"
    "<code>/admin premiumemoji</code> — turn premium custom emoji on/off\n"
    "<code>/admin rewards</code> — view reward settings (main Owner only)\n"
    "<code>/admin rewards daily &lt;amount|on|off&gt;</code>\n"
    "<code>/admin rewards referral &lt;amount|on|off&gt;</code>\n"
    "<code>/admin rewards mission &lt;key&gt; &lt;amount|on|off&gt;</code>\n"
    "<code>/admin rewards mission_label &lt;key&gt; &lt;label&gt;</code>\n"
    "<code>/admin rewards premium_day &lt;credits&gt;</code> · <code>max_days &lt;1-30&gt;</code>\n"
    "<code>/admin plan create &lt;plan_id&gt; | &lt;name&gt; | &lt;days&gt; | &lt;price_inr&gt;</code>\n"
    "<code>/admin plan list</code> — view every plan, active or removed\n"
    "<code>/admin plan remove &lt;plan_id&gt;</code>\n"
    "<code>/admin premium grant &lt;user_id&gt; &lt;days&gt;</code>\n"
    "<code>/admin premium revoke &lt;user_id&gt;</code>\n"
    "<code>/admin user &lt;telegram_id&gt;</code> — inspect registered user access\n"
    "<code>/admin ban &lt;telegram_id&gt; [reason_code]</code> — main Owner only\n"
    "<code>/admin unban &lt;telegram_id&gt;</code> — main Owner only\n"
    "<code>/admin payadmin add|remove &lt;user_id&gt;</code>\n"
    "<code>/admin admins add|remove &lt;user_id&gt;</code> — grant/revoke /admin access "
    "(main-admin only; the main admin itself can never be removed)\n"
    "<code>/admin admins list</code>\n"
    "<code>/admin transactions [user &lt;id&gt;|ref &lt;reference&gt;]</code>\n"
    "<code>/admin voters &lt;user_id&gt;</code> — that user's complete "
    "voting history, across every giveaway\n"
    "<code>/admin banner</code> — set the /start welcome photo\n"
    "<code>/admin paymentqr</code> — set the QR code shown at checkout\n"
    "<code>/admin audit</code>\n"
    "<code>/admin security</code> — recent security/admin events\n"
    "<code>/admin review</code> — moderation review queue\n"
    "<code>/admin analytics [days]</code> — cross-giveaway analytics\n"
    "<code>/admin health</code> — VPS health metrics (container CPU-aware)\n"
    "<code>/admin chats</code> — re-check known chat IDs\n"
    "<code>/admin broadcast</code> — inspect DM audience and skipped users\n"
    "<code>/admin backup [now]</code> — encrypted backup status/create\n"
    "<code>/admin maintenance on|off</code> — pause new setup; live giveaways continue\n"
    "<code>/broadcast</code> — reply to any message with this to DM-copy "
    "it to everyone who has ever started the bot\n"
)


async def _read_limited_gzip(raw: bytes, *, limit_bytes: int = 512 * 1024 * 1024) -> bytes:
    with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as handle:
        result = handle.read(limit_bytes + 1)
        if len(result) > limit_bytes or handle.read(1):
            raise ValueError("The compressed legacy archive expands beyond the import safety limit")
        return result


async def _merge_bulk_backup_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Collect multipart ciphertext and merge one fully validated legacy bundle."""
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None or message.document is None:
        return
    permissions: Permissions | None = context.bot_data.get("permissions")
    if permissions is None or not permissions.is_owner(user.id) or message.chat.type != "private":
        return

    document = message.document
    filename = Path(document.file_name or "").name
    match = re.fullmatch(r"zevix_bulk_merge_([a-f0-9]{12})\.part(\d{4})-of-(\d{4})", filename)
    if not match:
        await message.reply_text(
            "❌ Expected a ZEVIX bulk recovery part named "
            "<code>zevix_bulk_merge_&lt;id&gt;.part0001-of-000N</code>.",
            parse_mode="HTML",
        )
        return

    bundle_id, part_index_text, total_text = match.groups()
    part_index, total_parts = int(part_index_text), int(total_text)
    if not (1 <= part_index <= total_parts <= 1000):
        await message.reply_text("❌ Invalid bulk recovery part numbering. No data was changed.")
        return

    max_part_bytes = 18 * 1024 * 1024
    if document.file_size is not None and document.file_size > max_part_bytes:
        await message.reply_text("❌ This part is over the supported 18 MiB limit. No data was changed.")
        return

    backup = context.bot_data.get("backup_service")
    records = context.bot_data.get("records")
    storage = getattr(records, "storage", None)
    if backup is None or not backup.enabled or storage is None:
        await message.reply_text("❌ Encrypted merge is unavailable; no records were changed.")
        return

    backup_root = Path(backup.backup_dir)
    incoming_dir = backup_root / "legacy-imports"
    bundle_dir = incoming_dir / bundle_id
    incoming_dir.mkdir(parents=True, exist_ok=True)
    incoming_dir.chmod(0o700)
    bundle_dir.mkdir(parents=True, exist_ok=True)
    bundle_dir.chmod(0o700)
    completed_path = bundle_dir / "completed.json"
    if completed_path.exists():
        await message.reply_text("✅ This recovery bundle has already been imported. No duplicate merge was run.")
        return

    part_path = bundle_dir / f"part_{part_index:04d}.bin"
    metadata_path = bundle_dir / "parts.json"
    try:
        remote = await context.bot.get_file(document.file_id)
        remote_size = getattr(remote, "file_size", None)
        if remote_size is not None and remote_size > max_part_bytes:
            raise ValueError("Telegram reports this part is over 18 MiB")
        temp_path = bundle_dir / f"part_{part_index:04d}.download.tmp"
        await remote.download_to_drive(custom_path=str(temp_path))
        temp_path.chmod(0o600)
        part_bytes = temp_path.read_bytes()
        part_hash = hashlib.sha256(part_bytes).hexdigest()

        if metadata_path.exists():
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            if int(metadata.get("total_parts", 0)) != total_parts:
                raise ValueError("This bundle ID was previously used with a different part count")
        else:
            metadata = {
                "bundle_id": bundle_id,
                "total_parts": total_parts,
                "owner_id": int(user.id),
                "received": {},
                "created_at": time.time(),
            }

        if int(metadata.get("owner_id", 0)) != int(user.id):
            raise ValueError("Bundle part owner does not match the original sender")

        received = metadata.setdefault("received", {})
        existing = received.get(str(part_index))
        if existing:
            if existing.get("sha256") != part_hash:
                raise ValueError("A different file was already stored for this part number")
            temp_path.unlink(missing_ok=True)
        else:
            os.replace(temp_path, part_path)
            received[str(part_index)] = {
                "sha256": part_hash,
                "bytes": len(part_bytes),
            }

        metadata_tmp = metadata_path.with_suffix(".json.tmp")
        metadata_tmp.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        metadata_tmp.chmod(0o600)
        os.replace(metadata_tmp, metadata_path)

        received_count = len(received)
        if received_count < total_parts:
            missing = [
                str(index).zfill(4)
                for index in range(1, total_parts + 1)
                if str(index) not in received
            ]
            await message.reply_text(
                f"📦 Recovery part saved: <b>{received_count}/{total_parts}</b>. "
                f"Missing part(s): <code>{', '.join(missing[:20])}</code>."
                + (" …" if len(missing) > 20 else "")
                + "\nSend the remaining parts; no live records have been changed.",
                parse_mode="HTML",
            )
            return

        combined_path = bundle_dir / f"zevix_bulk_merge_{bundle_id}.fernet"
        total_bytes = sum(int(row.get("bytes", 0)) for row in received.values())
        if total_bytes <= 0 or total_bytes > 512 * 1024 * 1024:
            raise ValueError("Combined recovery bundle is empty or exceeds the 512 MiB safety limit")
        free_before_assembly = shutil.disk_usage(backup_root).free
        if free_before_assembly < total_bytes + 32 * 1024 * 1024:
            raise ValueError("Not enough free runtime-volume space to assemble the bundle safely")
        with open(combined_path.with_suffix(".fernet.tmp"), "wb") as output:
            for index in range(1, total_parts + 1):
                source = bundle_dir / f"part_{index:04d}.bin"
                metadata_entry = received.get(str(index))
                if not source.exists() or not isinstance(metadata_entry, dict):
                    raise ValueError(f"Part {index}/{total_parts} is missing from the local recovery folder")
                digest = hashlib.sha256()
                byte_count = 0
                with open(source, "rb") as part:
                    while True:
                        block = part.read(1024 * 1024)
                        if not block:
                            break
                        digest.update(block)
                        byte_count += len(block)
                        output.write(block)
                if digest.hexdigest() != metadata_entry.get("sha256") or byte_count != int(metadata_entry.get("bytes", -1)):
                    raise ValueError(f"Part {index}/{total_parts} failed its stored SHA-256/size check")
            output.flush()
            os.fsync(output.fileno())
        combined_path.with_suffix(".fernet.tmp").chmod(0o600)
        os.replace(combined_path.with_suffix(".fernet.tmp"), combined_path)
        payload = backup.decrypt_backup_payload(str(combined_path))

        if payload.get("format") != "zevix_bulk_merge_v1":
            raise ValueError("Unsupported bulk-merge bundle format")
        manifest = payload.get("manifest")
        if not isinstance(manifest, dict) or manifest.get("all_sources_complete") is not True:
            raise ValueError("The recovery scanner did not verify every source file/message")
        backup_count = int(manifest.get("backup_files_count", 0))
        backup_inventory = manifest.get("backup_files")
        if not isinstance(backup_inventory, list) or len(backup_inventory) != backup_count:
            raise ValueError("The backup file inventory does not match the manifest count")
        if backup_count < 1 or int(manifest.get("backup_file_failures", 0)):
            raise ValueError("The bundle reports missing, corrupt or incompatible backup files")
        if int(manifest.get("backup_files_validated", 0)) != backup_count:
            raise ValueError("The number of validated backup files does not match the inventory")
        if any(not isinstance(row, dict) or row.get("status") != "DECRYPTED_AND_VALIDATED" for row in backup_inventory):
            raise ValueError("At least one backup is not marked DECRYPTED_AND_VALIDATED")
        if int(manifest.get("storage_record_parse_failures", 0)) != 0:
            raise ValueError("At least one STORAGE_RECORD message failed parsing")

        records_blob = base64.b64decode(payload.get("records_gzip_b64", ""), validate=True)
        history_blob = base64.b64decode(payload.get("history_gzip_b64", ""), validate=True)
        records_raw = await _read_limited_gzip(records_blob)
        history_raw = await _read_limited_gzip(history_blob)
        incoming_records = json.loads(records_raw.decode("utf-8"))
        history = json.loads(history_raw.decode("utf-8"))
        if not isinstance(incoming_records, dict):
            raise ValueError("The compressed record index is not an object")
        if not isinstance(history, dict):
            raise ValueError("The historical audit archive is not an object")
        snapshot_versions = history.get("snapshot_record_versions")
        storage_messages = history.get("storage_record_messages")
        if not isinstance(snapshot_versions, list) or not isinstance(storage_messages, list):
            raise ValueError("The historical version archive is incomplete")
        if len(storage_messages) != int(manifest.get("storage_record_messages", 0)):
            raise ValueError("The number of parsed STORAGE_RECORD messages does not match the manifest")
        if len(snapshot_versions) != int(manifest.get("history_snapshot_record_versions", 0)):
            raise ValueError("The number of snapshot versions does not match the manifest")

        channel_inventory = payload.get("channel_inventory")
        if not isinstance(channel_inventory, list):
            raise ValueError("The account channel inventory is missing or malformed")
        if len(channel_inventory) != int(manifest.get("channel_dialogs_scanned", -1)):
            raise ValueError("The channel inventory count does not match the manifest")
        if len(incoming_records) != int(manifest.get("merged_record_count", -1)):
            raise ValueError("The merged record count does not match the manifest")

        # Persist audit evidence first; it does not touch the live database.
        stamp = int(time.time())
        manifest_path = backup_root / f"legacy-migration-{stamp}.json"
        history_path = incoming_dir / f"legacy-history-{bundle_id}.json.gz"
        channels_path = incoming_dir / f"legacy-channels-{bundle_id}.json"
        required_archive_bytes = len(history_blob) + len(
            json.dumps(channel_inventory, ensure_ascii=False, default=str).encode("utf-8")
        ) + len(json.dumps(manifest, ensure_ascii=False, default=str).encode("utf-8")) + 16 * 1024 * 1024
        if shutil.disk_usage(backup_root).free < required_archive_bytes:
            raise ValueError("Not enough free runtime-volume space to preserve all recovery history safely")
        manifest_tmp = manifest_path.with_suffix(".json.tmp")
        manifest_tmp.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        manifest_tmp.chmod(0o600)
        os.replace(manifest_tmp, manifest_path)
        history_tmp = history_path.with_suffix(".json.gz.tmp")
        history_tmp.write_bytes(history_blob)
        history_tmp.chmod(0o600)
        os.replace(history_tmp, history_path)
        channels_tmp = channels_path.with_suffix(".json.tmp")
        channels_tmp.write_text(
            json.dumps(channel_inventory, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        channels_tmp.chmod(0o600)
        os.replace(channels_tmp, channels_path)

        merge_result = await storage.merge_snapshot_records(incoming_records)
        completion = {
            "bundle_id": bundle_id,
            "filename": filename,
            "owner_id": int(user.id),
            "completed_at": time.time(),
            "manifest_file": str(manifest_path.name),
            "history_archive": str(history_path.name),
            "channel_inventory_archive": str(channels_path.name),
            "merge_result": merge_result,
        }
        completed_tmp = completed_path.with_suffix(".json.tmp")
        completed_tmp.write_text(json.dumps(completion, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        completed_tmp.chmod(0o600)
        os.replace(completed_tmp, completed_path)

        # The source backup files are already preserved on the owner's PC.
        # Keep only the merged audit archive, manifest, channel report and
        # completion marker on Railway; remove temporary transport parts.
        for temporary in bundle_dir.glob("part_*.bin"):
            temporary.unlink(missing_ok=True)
        combined_path.unlink(missing_ok=True)
        context.user_data.pop("awaiting_bulk_backup_merge", None)
        audit_warning = ""
        audit = context.bot_data.get("audit_service")
        if audit is not None:
            try:
                await audit.log(
                    "legacy_bulk_backup_merged",
                    user.id,
                    details={
                        "bundle_id": bundle_id,
                        "backup_files": backup_count,
                        "storage_record_messages": int(manifest.get("storage_record_messages", 0)),
                        "source_records": int(merge_result.get("source_records", 0)),
                        "added": int(merge_result.get("added", 0)),
                        "updated": int(merge_result.get("updated", 0)),
                    },
                )
            except Exception:
                audit_warning = "\n<i>Audit mirror logging failed; the local merge itself completed.</i>"

        channel_counts = manifest.get("channel_membership_counts", {})
        await message.reply_text(
            "✅ <b>LEGACY BULK MERGE COMPLETE</b>\n\n"
            f"Encrypted backup files validated: <b>{backup_count}</b>\n"
            f"STORAGE_RECORD messages preserved: <b>{len(storage_messages)}</b>\n"
            f"Snapshot record versions archived: <b>{len(snapshot_versions)}</b>\n"
            f"Unique/latest records considered: <b>{len(incoming_records)}</b>\n"
            f"Records added: <b>{int(merge_result.get('added', 0))}</b>\n"
            f"Records updated: <b>{int(merge_result.get('updated', 0))}</b>\n"
            f"Current active-giveaway records protected: <b>{int(merge_result.get('protected_active_giveaway_records', 0))}</b>\n"
            f"Old active giveaways archived (not resumed): <b>{int(merge_result.get('archived_legacy_active_giveaways', 0))}</b>\n"
            f"Bot-present channels/groups discovered: <b>{int(manifest.get('confirmed_bot_present_channels', 0))}</b> "
            f"(admin {int(channel_counts.get('ADMIN', 0))}, member {int(channel_counts.get('MEMBER', 0))})\n\n"
            "Previous Railway snapshot preserved. Full historical versions retained in the compressed archive on the runtime volume."
            f"{audit_warning}",
            parse_mode="HTML",
        )
    except Exception as exc:
        await message.reply_text(
            "❌ Bulk merge refused/failed safely: "
            f"<code>{esc(type(exc).__name__)}</code>. "
            "The live Railway snapshot was not replaced. Parts are retained for diagnosis; fix the source issue before retrying.",
            parse_mode="HTML",
        )


async def restore_backup_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner-only import of an encrypted snapshot forwarded from the configured storage chat.

    Telegram's Bot API does not expose historical chat messages. The owner
    explicitly forwards the selected .fernet document after arming restore
    with /admin backup restore.
    """
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None or message.document is None:
        return
    if context.user_data.get("awaiting_bulk_backup_merge"):
        await _merge_bulk_backup_document(update, context)
        return

    permissions: Permissions | None = context.bot_data.get("permissions")
    if permissions is None or not permissions.is_owner(user.id):
        return
    if message.chat.type != "private":
        return
    if not context.user_data.get("awaiting_backup_restore"):
        return

    document = message.document
    filename = (document.file_name or "").strip()
    if not (filename.startswith("zevix_snapshot_") and filename.lower().endswith(".fernet")):
        await message.reply_text(
            "❌ Please forward a ZEVIX encrypted snapshot file "
            "(zevix_snapshot_*.fernet) from the configured storage channel."
        )
        return

    max_download_bytes = 20 * 1024 * 1024
    if document.file_size is not None and document.file_size > max_download_bytes:
        await message.reply_text(
            "❌ This backup is larger than Telegram Bot API's 20 MB download limit. "
            "This file cannot be imported through the bot."
        )
        return

    origin = message.forward_origin
    source_chat = getattr(origin, "chat", None) if origin is not None else None
    if source_chat is None or int(source_chat.id) != int(CONFIG.storage_chat_id):
        await message.reply_text(
            "❌ The file must be forwarded directly from the configured private storage channel."
        )
        return

    backup = context.bot_data.get("backup_service")
    records = context.bot_data.get("records")
    storage = getattr(records, "storage", None)
    if backup is None or not backup.enabled:
        await message.reply_text("❌ Encrypted backup restore is unavailable. Check BACKUP_ENCRYPTION_KEY.")
        return
    if storage is None:
        await message.reply_text("❌ Storage is not initialized; no data was changed.")
        return

    backup_dir = Path(backup.backup_dir)
    incoming_dir = backup_dir / "incoming"
    incoming_dir.mkdir(parents=True, exist_ok=True)
    temp_path = None
    writer_stopped = False
    try:
        telegram_file = await context.bot.get_file(document.file_id)
        remote_size = getattr(telegram_file, "file_size", None)
        if remote_size is not None and remote_size > max_download_bytes:
            await message.reply_text(
                "❌ This backup is larger than Telegram Bot API's 20 MB download limit."
            )
            return

        with tempfile.NamedTemporaryFile(
            prefix="restore-", suffix=".fernet", dir=incoming_dir, delete=False
        ) as handle:
            temp_path = handle.name

        await telegram_file.download_to_drive(custom_path=temp_path)

        # Drain pending storage writes and pause the writer before replacing
        # the checkpoint. restore_backup() also preserves the old snapshot.
        await storage.stop()
        writer_stopped = True
        backup.restore_backup(temp_path, overwrite=True)
        load_result = await storage.rebuild_indexes()

        audit = context.bot_data.get("audit_service")
        if audit is not None:
            await audit.log(
                "backup_restored",
                user.id,
                details={
                    "source": "owner_forwarded_storage_backup",
                    "filename": filename,
                    "records_restored": int(load_result.get("loaded", 0)),
                },
            )

        context.user_data.pop("awaiting_backup_restore", None)
        await message.reply_text(
            "✅ Encrypted backup restored successfully.\n"
            f"Records loaded: {int(load_result.get('loaded', 0))}\n"
            f"Corrupt records skipped: {int(load_result.get('corrupt', 0))}\n"
            "The previous Railway snapshot was preserved before replacement."
        )
    except Exception as exc:
        await message.reply_text(
            "❌ Backup restore failed: "
            f"{esc(type(exc).__name__)}. Check that BACKUP_ENCRYPTION_KEY matches "
            "the key used when this backup was created. The old snapshot was preserved."
        )
    finally:
        if writer_stopped:
            storage.start()
        if temp_path:
            try:
                Path(temp_path).unlink(missing_ok=True)
            except OSError:
                pass





async def _giveaway_channels_panel(update, context):
    """Show every distinct destination currently used by an active giveaway."""
    user = getattr(update, "effective_user", None)
    chat = getattr(update, "effective_chat", None)
    message = getattr(update, "effective_message", None) or getattr(update, "message", None)
    if (
        user is None or chat is None or message is None
        or chat.type != "private"
        or int(user.id) != int(CONFIG.owner_id)
    ):
        if message is not None:
            await message.reply_text("❌ Main Owner access only. Open this report in the private Bot chat.")
        return

    giveaway_service = context.bot_data.get("giveaway_service")
    if giveaway_service is None:
        await message.reply_text("❌ Giveaway service is not ready.")
        return

    active = await giveaway_service.list_active()
    if not active:
        await message.reply_text(
            "📡 <b>LIVE GIVEAWAY CHANNELS</b>\n\n"
            "There are no active giveaways, so no live giveaway destinations are currently in use.",
            parse_mode="HTML",
        )
        return

    # Resolve every stored reference through Telegram first. That lets a
    # legacy @username and a newer numeric chat ID collapse into one channel.
    references = {}
    for campaign in active:
        raw = campaign.data.get("channel_id")
        if raw in (None, ""):
            continue
        ref = str(raw).strip()
        key = ref.casefold() if ref.startswith("@") else ref
        references.setdefault(key, {"ref": ref, "campaigns": []})["campaigns"].append(campaign)

    if not references:
        await message.reply_text(
            "⚠️ <b>ACTIVE GIVEAWAYS FOUND, BUT NONE HAS A SAVED CHANNEL ID.</b>\n"
            "Use <code>/admin giveaways</code> to inspect the affected records.",
            parse_mode="HTML",
        )
        return

    async def resolve_reference(item):
        ref = item["ref"]
        api_ref = int(ref) if ref.lstrip("-").isdigit() else ref
        try:
            channel = await context.bot.get_chat(api_ref)
            return {
                "key": str(channel.id),
                "chat": channel,
                "campaigns": item["campaigns"],
                "ref": ref,
                "lookup_error": None,
            }
        except TelegramError as exc:
            return {
                "key": ref.casefold() if ref.startswith("@") else ref,
                "chat": None,
                "campaigns": item["campaigns"],
                "ref": ref,
                "lookup_error": type(exc).__name__,
            }
        except Exception as exc:
            return {
                "key": ref.casefold() if ref.startswith("@") else ref,
                "chat": None,
                "campaigns": item["campaigns"],
                "ref": ref,
                "lookup_error": type(exc).__name__,
            }

    resolved = await asyncio.gather(*(resolve_reference(item) for item in references.values()))
    grouped = {}
    for item in resolved:
        group = grouped.setdefault(item["key"], {
            "chat": item["chat"],
            "campaigns": [],
            "lookup_error": item["lookup_error"],
            "refs": set(),
        })
        group["campaigns"].extend(item["campaigns"])
        group["refs"].add(item["ref"])
        if group["chat"] is None and item["chat"] is not None:
            group["chat"] = item["chat"]
            group["lookup_error"] = None

    bot_id = getattr(context.bot, "id", None)
    if bot_id is None:
        try:
            bot_id = (await context.bot.get_me()).id
        except Exception:
            bot_id = None

    async def inspect_group(group):
        if group["chat"] is None:
            group["bot_status"] = "UNKNOWN"
            return
        if bot_id is None:
            group["bot_status"] = "UNKNOWN"
            return
        try:
            member = await context.bot.get_chat_member(
                chat_id=group["chat"].id,
                user_id=int(bot_id),
            )
            raw_status = getattr(member, "status", "unknown")
            status = str(getattr(raw_status, "value", raw_status)).lower().split(".")[-1]
            if status in {"administrator", "creator"}:
                group["bot_status"] = "ADMIN"
            elif status in {"left", "kicked"}:
                group["bot_status"] = "NOT IN CHANNEL"
            else:
                group["bot_status"] = "NOT ADMIN"
        except Exception as exc:
            group["bot_status"] = f"UNKNOWN ({type(exc).__name__})"

    await asyncio.gather(*(inspect_group(group) for group in grouped.values()))

    lines = [
        "📡 <b>LIVE GIVEAWAY CHANNELS</b>",
        f"Active giveaways: <b>{len(active)}</b> · Active channels: <b>{len(grouped)}</b>",
        "<i>Built from active giveaway records, including older campaigns without a connected-channel link.</i>",
        "",
    ]
    groups_sorted = sorted(
        grouped.values(),
        key=lambda group: str(
            getattr(group["chat"], "title", None)
            or getattr(group["chat"], "username", None)
            or next(iter(group["refs"]), "Unknown")
        ).casefold(),
    )
    for group in groups_sorted:
        channel = group["chat"]
        title = (
            getattr(channel, "title", None)
            or (f"@{channel.username}" if getattr(channel, "username", None) else None)
            or next(iter(group["refs"]), "Unknown channel")
        )
        channel_id = str(getattr(channel, "id", None) or next(iter(group["refs"]), "Unknown"))
        username = getattr(channel, "username", None) if channel is not None else None
        status = group["bot_status"]
        status_icon = "👑" if status == "ADMIN" else ("⛔" if status == "NOT IN CHANNEL" else ("⚠️" if status.startswith("UNKNOWN") else "🔸"))
        lines.extend([
            f"<b>{esc(str(title)[:100])}</b>",
            f"Channel ID: <code>{esc(channel_id)}</code>"
            + (f" · @{esc(username)}" if username else ""),
            f"Bot access: {status_icon} <b>{esc(status)}</b>",
            f"Running giveaways: <b>{len(group['campaigns'])}</b>",
        ])
        for campaign in sorted(group["campaigns"], key=lambda row: row.created_at):
            data = campaign.data or {}
            title_text = esc(str(data.get("title") or "Giveaway")[:90])
            giveaway_id = esc(str(campaign.id))
            host_id = esc(str(data.get("host_id") or "unknown"))
            lines.append(f"• {title_text} · <code>{giveaway_id}</code> · host <code>{host_id}</code>")
        lines.append("")

    # Stay comfortably below Telegram's message limit, even with many
    # active campaigns on one destination. The Owner Panel adapter adds
    # its Back button to the first page automatically.
    chunks = []
    current = []
    current_size = 0
    for line in lines:
        addition = len(line) + (1 if current else 0)
        if current and current_size + addition > 3400:
            chunks.append("\n".join(current))
            current = [line]
            current_size = len(line)
        else:
            current.append(line)
            current_size += addition
    if current:
        chunks.append("\n".join(current))
    for chunk in chunks:
        await message.reply_text(chunk, parse_mode="HTML")


async def owner_panel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show the private control panel to the configured main Owner only."""
    query = update.callback_query
    if query.message is None or query.message.chat.type != "private" or update.effective_user.id != CONFIG.owner_id:
        await query.answer("❌ Owner access only.", show_alert=True)
        return
    await query.answer()
    await safe_edit(
        query,
        "👑 <b>ZEVIX OWNER PANEL</b>\n\n"
        "Private controls for the main Owner. Choose a section below.\n"
        "<i>Only your configured Telegram Owner ID can open this panel.</i>",
        parse_mode="HTML",
        reply_markup=owner_panel_keyboard(),
    )


class _OwnerPanelReply:
    """Adapt existing message-based admin screens to callback panel clicks."""
    def __init__(self, query, bot):
        self.query = query
        self.bot = bot
        self.edited = False

    async def reply_text(self, text, *args, **kwargs):
        if self.edited:
            return await self.bot.send_message(
                chat_id=self.query.message.chat_id, text=text, *args, **kwargs
            )
        self.edited = True
        keyboard = kwargs.get("reply_markup")
        back = _owner_button("↩️ OWNER PANEL", "owner_panel")
        if keyboard is None:
            kwargs["reply_markup"] = InlineKeyboardMarkup([[back]])
        else:
            rows = [list(row) for row in keyboard.inline_keyboard]
            rows.append([back])
            kwargs["reply_markup"] = InlineKeyboardMarkup(rows)
        return await self.query.edit_message_text(text=text, *args, **kwargs)


async def _welcome_dm_admin(update, context, rest):
    """Main-Owner control screen for one-time Force-Join welcome DMs."""
    message = getattr(update, "effective_message", None) or getattr(update, "message", None)
    user = getattr(update, "effective_user", None)
    chat = getattr(update, "effective_chat", None)
    if message is None or user is None or chat is None:
        return
    if chat.type != "private" or int(user.id) != int(CONFIG.owner_id):
        await message.reply_text("❌ Run Force-Join Welcome DM controls in the private Bot chat as the main Owner.")
        return

    service = context.bot_data.get("join_welcome_service")
    if service is None:
        await message.reply_text("❌ Join Welcome DM service is not ready.")
        return

    action = str(rest[0]).strip().lower() if rest else "status"
    audit = context.bot_data.get("audit_service")

    if action in {"on", "off"}:
        enabled = await service.set_enabled(action == "on")
        if audit is not None:
            await audit.log("join_welcome_dm_enabled" if enabled else "join_welcome_dm_disabled", user.id)
    elif action == "add":
        if len(rest) < 2:
            await message.reply_text("Usage: <code>/admin welcomedm add @username_or_chat_id</code>", parse_mode="HTML")
            return
        try:
            record, created = await service.add_target(rest[1], added_by=user.id)
        except ValueError as exc:
            await message.reply_text(f"❌ {esc(str(exc))}")
            return
        if audit is not None:
            await audit.log("join_welcome_target_added", user.id, details={"chat_id": record.data.get("chat_id")})
        await message.reply_text(
            f"✅ <b>{'Attached' if created else 'Re-activated'}</b>: {esc(record.data.get('title') or rest[1])}\n"
            f"Chat ID: <code>{esc(record.data.get('chat_id'))}</code>\n"
            "New group members receive a private-to-them welcome without starting the Bot. "
            "Channel links can send a real DM only when the invite link requires an admin-approved join request.",
            parse_mode="HTML",
        )
        rest = []
    elif action == "remove":
        if len(rest) < 2:
            await message.reply_text("Usage: <code>/admin welcomedm remove @username_or_chat_id</code>", parse_mode="HTML")
            return
        removed = await service.remove_target(rest[1])
        if removed is None:
            await message.reply_text("No active welcome target matched that username/chat ID.")
            return
        if audit is not None:
            await audit.log("join_welcome_target_removed", user.id, details={"chat_id": removed.data.get("chat_id")})
    elif action != "status":
        await message.reply_text(
            "Usage: <code>/admin welcomedm</code> · <code>on</code> · <code>off</code> · "
            "<code>add @username_or_chat_id</code> · <code>remove @username_or_chat_id</code>",
            parse_mode="HTML",
        )
        return

    targets = await service.list_targets()
    lines = [
        "👋 <b>FORCE-JOIN WELCOME DM</b>",
        "",
        f"Status: <b>{'ON' if service.enabled else 'OFF'}</b>",
        f"Attached chats: <b>{len(targets)}</b>",
        "",
        "<b>Attached channels/groups:</b>",
    ]
    if targets:
        for target in targets[:25]:
            username = target.data.get("username")
            suffix = f" · @{esc(username)}" if username else ""
            lines.append(
                f"• {esc(target.data.get('title') or 'Chat')}{suffix} "
                f"(<code>{esc(target.data.get('chat_id'))}</code>)"
            )
        if len(targets) > 25:
            lines.append(f"…and {len(targets) - 25} more. Use /admin welcomedm to refresh.")
    else:
        lines.append("No extra chats attached. The global and active-giveaway Force-Join channels are also detected automatically.")
    lines.extend([
        "",
        "Add: <code>/admin welcomedm add @username_or_chat_id</code>",
        "Remove: <code>/admin welcomedm remove @username_or_chat_id</code>",
        "Groups/supergroups: the Bot needs administrator permission 'Send Welcome Messages'.",
        "Their welcome is private to the joining member in the group timeline; it is not a normal one-to-one bot chat.",
        "Channels: the invite link must require admin approval (Join Request), and the Bot needs 'Invite Users'.",
        "Join-request links can receive a real private DM for five minutes while the request is pending.",
        "Each genuine join event gets one welcome; replayed Telegram updates are deduplicated.",
    ])
    toggle_label = "Turn OFF" if service.enabled else "Turn ON"
    toggle_action = "off" if service.enabled else "on"
    keyboard = InlineKeyboardMarkup([
        [_owner_button(toggle_label, f"owner_panel:join_welcome_dm_{toggle_action}")],
        [_owner_button("↩ OWNER PANEL", "owner_panel")],
    ])
    await message.reply_text("\n".join(lines), parse_mode="HTML", reply_markup=keyboard)


async def owner_panel_action_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Run existing admin dashboards through owner-only inline shortcuts."""
    query = update.callback_query
    if query.message is None or query.message.chat.type != "private" or update.effective_user.id != CONFIG.owner_id:
        await query.answer("❌ Owner access only.", show_alert=True)
        return
    await query.answer()
    action = (query.data or "").partition(":")[2]
    if not action:
        await owner_panel_callback(update, context)
        return

    from types import SimpleNamespace
    panel_update = SimpleNamespace(
        message=_OwnerPanelReply(query, context.bot),
        effective_user=update.effective_user,
        effective_chat=query.message.chat,
    )

    if action == "overview":
        await _overview(panel_update, context)
    elif action == "storage":
        await _storage(panel_update, context)
    elif action == "ai_filter":
        await panel_update.message.reply_text(
            "🤖 <b>AI & FILTERS</b>\\n\\nChoose the AI health view or manage local filter terms.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [_owner_button("AI moderation status", "owner_panel:ai")],
                [_owner_button("View / edit filter terms", "owner_panel:filter")],
                [_owner_button("↩ OWNER PANEL", "owner_panel")],
            ]),
        )
    elif action == "ai":
        await _ai(panel_update, context)
    elif action == "filter":
        await _filter(panel_update, context, ["view"])
    elif action == "moderation":
        await _moderation(panel_update, context, [])
    elif action == "premiumemoji":
        await _premiumemoji(panel_update, context, [])
    elif action == "plans":
        await _plan(panel_update, context, ["list"])
    elif action == "users":
        user_tools = InlineKeyboardMarkup([
            [_owner_button("🔎 LOOK UP USER", "owner_user:lookup")],
            [_owner_button("💎 GRANT / EXTEND PREMIUM", "owner_user:grant")],
            [_owner_button("↘ REVOKE PREMIUM", "owner_user:revoke")],
            [_owner_button("⛔ BAN FROM BOT", "owner_user:ban")],
            [_owner_button("✓ RESTORE BOT ACCESS", "owner_user:unban")],
            [_owner_button("↩ OWNER PANEL", "owner_panel")],
        ])
        await panel_update.message.reply_text(
            "👥 <b>USERS & PREMIUM</b>\n\n"
            "Choose one action. The next message will ask for the Telegram numeric ID "
            "(and Premium days or a short ban reason where required).\n\n"
            "<b>Bot ban is a persistent restriction from this bot only.</b> "
            "It is not triggered by display-name moderation. The configured main Owner cannot be banned.",
            parse_mode="HTML",
            reply_markup=user_tools,
        )
    elif action == "giveaway_channels":
        await _giveaway_channels_panel(panel_update, context)
    elif action == "join_welcome_dm":
        await _welcome_dm_admin(panel_update, context, [])
    elif action == "join_welcome_dm_on":
        await _welcome_dm_admin(panel_update, context, ["on"])
    elif action == "join_welcome_dm_off":
        await _welcome_dm_admin(panel_update, context, ["off"])
    elif action == "operations":
        await panel_update.message.reply_text(
            "🧰 <b>OPERATIONS</b>\\n\\nChoose one system operation.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [_owner_button("System health", "owner_panel:health")],
                [_owner_button("Backup status", "owner_panel:backup")],
                [_owner_button("Create backup now", "owner_panel:backup_now")],
                [_owner_button("Restore backup", "owner_panel:backup_restore")],
                [_owner_button("Maintenance controls", "owner_panel:maintenance")],
                [_owner_button("↩ OWNER PANEL", "owner_panel")],
            ]),
        )
    elif action == "bot_admins":
        permissions = context.bot_data["permissions"]
        lines = [
            "👑 <b>BOT ADMINS</b>\n",
            f"Main Owner: <code>{CONFIG.owner_id}</code> (permanent)",
        ]
        lines.extend(f"• <code>{uid}</code>" for uid in sorted(permissions.bot_admin_ids))
        lines.extend([
            "",
            "Add: <code>/admin admins add USER_ID</code>",
            "Remove: <code>/admin admins remove USER_ID</code>",
        ])
        await panel_update.message.reply_text("\n".join(lines), parse_mode="HTML")
    elif action == "payment_admins":
        if not CONFIG.payments_enabled:
            await panel_update.message.reply_text(
                "💳 Payment Admin controls are unavailable because payments are OFF."
            )
        else:
            await panel_update.message.reply_text(
                "💳 <b>PAYMENT ADMINS</b>\n\n"
                "Add: <code>/admin payadmin add USER_ID</code>\n"
                "Remove: <code>/admin payadmin remove USER_ID</code>",
                parse_mode="HTML",
            )
    elif action == "credit_requests":
        await owner_credit_requests_panel(panel_update.message, context)
    elif action == "rewards":
        await _community_rewards(panel_update, context, [])
    elif action == "transactions":
        await _transactions(panel_update, context, [])
    elif action == "voters":
        await _voters(panel_update, context, [])
    elif action == "audit_security":
        await panel_update.message.reply_text(
            "📜 <b>AUDIT & SECURITY</b>\\n\\nChoose the event history you want to inspect.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [_owner_button("Owner audit log", "owner_panel:audit")],
                [_owner_button("Security events", "owner_panel:security")],
                [_owner_button("↩ OWNER PANEL", "owner_panel")],
            ]),
        )
    elif action == "audit":
        await _audit(panel_update, context)
    elif action == "security":
        await _security_audit(panel_update, context)
    elif action == "review":
        await _moderation_review_dashboard(panel_update, context)
    elif action == "analytics":
        await _analytics_dashboard(panel_update, context, [])
    elif action == "health":
        await _health_dashboard(panel_update, context)
    elif action == "backup":
        await _backup_dashboard(panel_update, context, [])
    elif action == "backup_now":
        await _backup_dashboard(panel_update, context, ["now"])
    elif action == "backup_restore":
        await _backup_dashboard(panel_update, context, ["restore"])
    elif action == "maintenance":
        await _maintenance_toggle(panel_update, context, [])
    elif action == "maintenance_on":
        await _maintenance_toggle(panel_update, context, ["on"])
    elif action == "maintenance_off":
        await _maintenance_toggle(panel_update, context, ["off"])
    elif action == "banner":
        await _banner_start(panel_update, context)
    elif action == "paymentqr":
        await _paymentqr_start(panel_update, context)
    elif action == "broadcast":
        await panel_update.message.reply_text(
            "📢 <b>BROADCAST</b>\n\n"
            "Send or forward the message you want to broadcast, then reply to that message with <code>/broadcast</code>.\n"
            "Only the main Owner can run broadcasts.",
            parse_mode="HTML",
        )
    else:
        await panel_update.message.reply_text("Unknown Owner Panel section.")


async def owner_user_access_action_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Arm one explicit User/Premium action from the private main-Owner panel."""
    query = update.callback_query
    if (
        query.message is None
        or query.message.chat.type != "private"
        or update.effective_user is None
        or update.effective_user.id != CONFIG.owner_id
    ):
        await query.answer("❌ Main Owner access only.", show_alert=True)
        return
    action = (query.data or "").partition(":")[2].strip().lower()
    prompts = {
        "lookup": ("user", "Send the user's numeric Telegram ID."),
        "grant": ("premium_grant", "Send: <code>TELEGRAM_ID DAYS</code> — example: <code>123456789 30</code>."),
        "revoke": ("premium_revoke", "Send the user's numeric Telegram ID to revoke Premium."),
        "ban": ("ban", "Send: <code>TELEGRAM_ID reason_code</code>. This blocks access to this bot only."),
        "unban": ("unban", "Send the user's numeric Telegram ID to restore bot access."),
    }
    if action not in prompts:
        await query.answer("Unknown user action.", show_alert=True)
        return
    state_key, prompt = prompts[action]
    context.user_data["owner_user_access_pending"] = state_key
    await query.answer()
    await query.message.reply_text(
        f"👤 <b>USER ACCESS · {action.upper()}</b>\n\n{prompt}\n\n"
        "Tap Cancel below or type cancel to stop this action.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([[_owner_button("✖ CANCEL", "owner_user:cancel")]]),
    )


async def owner_user_access_cancel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if (
        query.message is None
        or query.message.chat.type != "private"
        or update.effective_user is None
        or update.effective_user.id != CONFIG.owner_id
    ):
        await query.answer("❌ Main Owner access only.", show_alert=True)
        return
    context.user_data.pop("owner_user_access_pending", None)
    await query.answer("Cancelled.")
    await query.edit_message_text("User access action cancelled.", reply_markup=InlineKeyboardMarkup([
        [_owner_button("👥 USERS & PREMIUM", "owner_panel:users")],
        [_owner_button("↩ OWNER PANEL", "owner_panel")],
    ]))


async def handle_owner_user_access_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Consume the next private text message for a pending main-Owner action."""
    action = context.user_data.get("owner_user_access_pending")
    if not action:
        return False

    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if user is None or message is None or chat is None:
        return False
    if chat.type != "private" or user.id != CONFIG.owner_id:
        context.user_data.pop("owner_user_access_pending", None)
        return False

    raw = str(message.text or "").strip()
    if raw.casefold() in {"/cancel", "cancel"}:
        context.user_data.pop("owner_user_access_pending", None)
        await message.reply_text("User access action cancelled.", reply_markup=InlineKeyboardMarkup([
            [_owner_button("👥 USERS & PREMIUM", "owner_panel:users")],
            [_owner_button("↩ OWNER PANEL", "owner_panel")],
        ]))
        return True

    parts = raw.split()
    if action in {"premium_grant", "premium_revoke"}:
        context.user_data.pop("owner_user_access_pending", None)
        operation = "grant" if action == "premium_grant" else "revoke"
        if len(parts) != (2 if operation == "grant" else 1):
            await message.reply_text(
                "❌ Invalid format. " + (
                    "Send TELEGRAM_ID DAYS (for example 123456789 30)." if operation == "grant"
                    else "Send only the numeric Telegram ID."
                )
            )
            return True
        await _premium(update, context, [operation, *parts])
        return True

    context.user_data.pop("owner_user_access_pending", None)
    action_name = "user" if action == "user" else action
    await _user_access(update, context, action_name, parts)
    return True



async def _giveaway_inventory(update, context, rest):
    """Read-only audit of active campaigns and their hosting-channel owners."""
    message = getattr(update, "effective_message", None) or update.message
    user = update.effective_user
    chat = update.effective_chat
    if user is None or chat is None or message is None:
        return
    if chat.type != "private" or int(user.id) != int(CONFIG.owner_id):
        await message.reply_text("❌ Run the giveaway ownership audit in the main Owner's private chat.")
        return
    if rest and (rest[0].lower() not in {"audit", "list", "repair"} or len(rest) > 1):
        await message.reply_text(
            "Usage: <code>/admin giveaways</code> (read-only) or "
            "<code>/admin giveaways repair</code> (unique exact matches only).",
            parse_mode="HTML",
        )
        return

    giveaway_service = context.bot_data.get("giveaway_service")
    records = context.bot_data.get("records")
    if giveaway_service is None or records is None:
        await message.reply_text("❌ Giveaway storage is not ready.")
        return

    if rest and rest[0].lower() == "repair":
        host_channel_service = context.bot_data.get("giveaway_host_channel_service")
        if host_channel_service is None:
            await message.reply_text("❌ Live hosting-channel permission verification is unavailable. No records were changed.")
            return

        resolved_channel_ids = {}
        for campaign in await giveaway_service.list_active():
            channel_ref = str(campaign.data.get("channel_id") or "").strip()
            if not channel_ref.startswith("@") or channel_ref in resolved_channel_ids:
                continue
            try:
                resolved_chat = await context.bot.get_chat(chat_id=channel_ref)
                if getattr(resolved_chat, "type", None) == "channel":
                    resolved_channel_ids[channel_ref] = int(resolved_chat.id)
            except Exception:
                # An unresolved username is deliberately left unchanged.
                continue

        result = await giveaway_service.repair_missing_host_channel_links(
            actor_id=int(user.id),
            resolved_channel_ids=resolved_channel_ids,
            host_channel_service=host_channel_service,
        )
        normalized = result["normalized"]
        repaired = result["repaired"]
        unresolved = result["unresolved"]
        lines = [
            "🛠 <b>SAFE LEGACY LINK REPAIR</b>",
            f"Username references normalized: <b>{len(normalized)}</b>",
            f"Ownership links repaired: <b>{len(repaired)}</b>",
            f"Left unresolved: <b>{len(unresolved)}</b>",
            "Public @usernames were pinned to the exact chat IDs Telegram returned.",
            "A hosting link was added only for one exact saved host/channel record after live admin-rights verification.",
            "No campaign was ended; no participant or vote was changed.",
            "",
        ]
        for item in normalized:
            lines.append(
                f"🔎 <code>{esc(item['giveaway_id'])}</code>: "
                f"<code>{esc(item['from'])}</code> → <code>{item['to']}</code>"
            )
        for item in repaired:
            lines.append(
                f"✅ <code>{esc(item['giveaway_id'])}</code> → "
                f"record <code>{esc(item['channel_record_id'])}</code>"
            )
        for item in unresolved:
            lines.append(
                f"⚠️ <code>{esc(item['giveaway_id'])}</code> — "
                f"{esc(item['reason'])} ({item['matches']} matching records)"
            )
        lines.extend([
            "",
            "Unresolved ownership must be fixed by the actual channel owner reconnecting the channel. "
            "Overlapping active campaigns remain active for their hosts to review; none are auto-ended.",
        ])
        await message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    active = await giveaway_service.list_active()
    if not active:
        await message.reply_text("✅ No active giveaways are stored.")
        return

    ownership_conflicts = {
        item["giveaway_id"]: item
        for item in await giveaway_service.active_host_channel_ownership_conflicts()
    }
    channel_conflicts = await giveaway_service.active_channel_conflicts()
    active.sort(key=lambda item: (str(item.data.get("channel_id") or ""), item.created_at))

    lines = [
        "🧾 <b>ACTIVE GIVEAWAY OWNERSHIP AUDIT</b>",
        f"Active campaigns: <b>{len(active)}</b>",
        "Read-only report: no campaign, participant or vote was changed.",
        "",
    ]
    for campaign in active:
        data = campaign.data
        giveaway_id = str(campaign.id)
        host_id = int(data.get("host_id") or 0)
        channel_id = data.get("channel_id")
        channel_record_id = data.get("hosting_channel_record_id")
        channel_record = await records.get(str(channel_record_id)) if channel_record_id else None
        channel_owner_id = (
            int(channel_record.data.get("owner_id") or 0)
            if channel_record is not None and channel_record.type == "GIVEAWAY_HOST_CHANNEL"
            else None
        )
        participants = await records.find("PARTICIPANT", giveaway_id=giveaway_id)
        mismatch = ownership_conflicts.get(giveaway_id)
        ownership_label = (
            f"⚠️ MISMATCH · record owner {channel_owner_id}"
            if mismatch and channel_owner_id is not None
            else "⚠️ UNVERIFIED · host-channel record missing"
            if mismatch
            else "✅ MATCH"
        )
        lines.extend([
            f"<b>{esc(data.get('title') or 'Giveaway')}</b>",
            f"ID: <code>{esc(giveaway_id)}</code>",
            f"Host: <code>{host_id}</code>",
            f"Hosting channel: <code>{esc(channel_id)}</code>",
            f"Channel owner: <code>{esc(channel_owner_id if channel_owner_id is not None else 'not linked')}</code>",
            f"Ownership: {ownership_label}",
            f"Participants: <b>{len(participants)}</b>",
            "",
        ])

    if channel_conflicts:
        lines.extend([
            "⚠️ <b>CHANNEL OVERLAPS</b>",
            "More than one active campaign is saved for these same destinations:",
        ])
        for channel_id, campaigns in sorted(channel_conflicts.items()):
            ids = ", ".join(str(item.id) for item in campaigns)
            lines.append(f"• <code>{esc(channel_id)}</code> · {len(campaigns)} campaigns · <code>{esc(ids)}</code>")
        lines.append("")

    if ownership_conflicts:
        lines.extend([
            "⚠️ <b>HOST/OWNER MISMATCHES</b>",
            "These legacy campaigns do not match the owner stored on their hosting-channel record:",
        ])
        for item in ownership_conflicts.values():
            lines.append(
                f"• <code>{esc(item['giveaway_id'])}</code> · host "
                f"<code>{item['host_id']}</code> · channel owner "
                f"<code>{esc(item['channel_owner_id'] if item['channel_owner_id'] is not None else 'missing')}</code>"
            )
        lines.append("")

    lines.append(
        "No legacy campaign was ended automatically. Ask the listed host to review its giveaway "
        "and use their normal <code>/end</code> flow only for campaigns they no longer want."
    )
    chunk: list[str] = []
    chunk_size = 0
    for line in lines:
        extra = len(line) + (1 if chunk else 0)
        if chunk and chunk_size + extra > 3500:
            await message.reply_text("\n".join(chunk), parse_mode="HTML")
            chunk = [line]
            chunk_size = len(line)
        else:
            chunk.append(line)
            chunk_size += extra
    if chunk:
        await message.reply_text("\n".join(chunk), parse_mode="HTML")


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        # Do not reveal that /admin exists differently for non-admins — just refuse.
        await update.message.reply_text("❌ Unknown command.")
        return

    args = context.args
    if not args:
        await update.message.reply_text(HELP, parse_mode="HTML")
        return

    sub = args[0].lower()
    rest = args[1:]

    # User bans and Premium entitlements are main-Owner operations only.
    # Other delegated Bot Admins retain the operational tools, not account
    # punishment or entitlement authority.
    if sub in {"user", "ban", "unban", "premium", "chats", "broadcast", "giveaways", "welcomedm", "complaints"} and not permissions.is_owner(update.effective_user.id):
        await update.message.reply_text("❌ Only the main Owner can use this operation.")
        return

    if sub in {"user", "ban", "unban"}:
        await _user_access(update, context, sub, rest)
    elif sub == "rewards":
        await _community_rewards(update, context, rest)
    elif sub == "overview":
        await _overview(update, context)
    elif sub == "storage":
        await _storage(update, context)
    elif sub == "ai":
        await _ai(update, context)
    elif sub == "filter":
        await _filter(update, context, rest)
    elif sub == "moderation":
        await _moderation(update, context, rest)
    elif sub == "channels":
        if not permissions.is_owner(update.effective_user.id):
            await update.message.reply_text("❌ Only the main Owner can view the full channel inventory.")
        else:
            await _channels(update, context)
    elif sub == "giveaways":
        await _giveaway_inventory(update, context, rest)
    elif sub == "complaints":
        await complaints_admin_cmd(update, context, rest)
    elif sub == "welcomedm":
        await _welcome_dm_admin(update, context, rest)
    elif sub == "premiumemoji":
        await _premiumemoji(update, context, rest)
    elif sub == "plan":
        await _plan(update, context, rest)
    elif sub == "premium":
        await _premium(update, context, rest)
    elif sub == "payadmin":
        await _payadmin(update, context, rest)
    elif sub == "admins":
        await _admins(update, context, rest)
    elif sub == "audit":
        await _audit(update, context)
    elif sub == "security":
        await _security_audit(update, context)
    elif sub == "review":
        await _moderation_review_dashboard(update, context)
    elif sub == "analytics":
        await _analytics_dashboard(update, context, rest)
    elif sub == "health":
        await _health_dashboard(update, context)
    elif sub == "chats":
        await _admin_chats(update, context)
    elif sub == "broadcast":
        await _admin_broadcast_audience(update, context)
    elif sub == "backup":
        await _backup_dashboard(update, context, rest)
    elif sub == "maintenance":
        await _maintenance_toggle(update, context, rest)
    elif sub == "transactions":
        await _transactions(update, context, rest)
    elif sub == "voters":
        await _voters(update, context, rest)
    elif sub == "banner":
        await _banner_start(update, context)
    elif sub == "paymentqr":
        await _paymentqr_start(update, context)
    else:
        await update.message.reply_text(HELP, parse_mode="HTML")


async def _user_access(update, context, action: str, rest: list[str]) -> None:
    """Main-Owner-only user lookup and explicit bot-wide ban lifecycle."""
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None or chat is None:
        return
    if chat.type != "private" or user.id != CONFIG.owner_id:
        await message.reply_text("❌ Run user access controls in the private chat as the configured main Owner.")
        return
    if not rest:
        await message.reply_text(
            "Usage: /admin user TELEGRAM_ID · /admin ban TELEGRAM_ID [reason_code] · /admin unban TELEGRAM_ID"
        )
        return

    valid, target_id, error = validate_telegram_id(rest[0])
    if not valid:
        await message.reply_text(f"❌ {esc(error)}")
        return

    records = context.bot_data["records"]
    ban_service = context.bot_data.get("user_ban_service")
    if action == "user":
        tracked = await records.find_one("BOT_USER", user_id=target_id)
        premium_service = context.bot_data.get("premium_service")
        premium_active = await premium_service.is_active(target_id) if premium_service else False
        premium_record = await premium_service.get_account(target_id) if premium_service else None
        expiry = premium_record.data.get("expires_at") if premium_record and premium_record.data else None
        lines = [
            "👤 <b>USER ACCESS</b>",
            f"Telegram ID: <code>{target_id}</code>",
            f"Bot started: <b>{'Yes' if tracked else 'Not recorded'}</b>",
            f"Bot access: <b>{'BANNED' if ban_service and ban_service.is_banned(target_id) else 'Active'}</b>",
            f"Premium: <b>{'Active' if premium_active else 'Inactive'}</b>",
        ]
        if tracked:
            name = " ".join(filter(None, [tracked.data.get("first_name"), tracked.data.get("last_name")]))
            lines.append(f"Name: {esc(name or 'Unknown')}")
            if tracked.data.get("username"):
                lines.append(f"Username: @{esc(tracked.data['username'])}")
        if expiry:
            lines.append(f"Premium expiry: <code>{esc(fmt_time(expiry))}</code>")
        lines.extend([
            "",
            f"Grant Premium: <code>/admin premium grant {target_id} DAYS</code>",
            f"Revoke Premium: <code>/admin premium revoke {target_id}</code>",
            f"Bot ban: <code>/admin ban {target_id} reason_code</code>",
            f"Restore: <code>/admin unban {target_id}</code>",
        ])
        await message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    if ban_service is None:
        await message.reply_text("❌ Persistent user access controls are not ready.")
        return

    audit: AuditService = context.bot_data["audit_service"]
    if action == "ban":
        raw_reason = "_".join(rest[1:]).strip().casefold() if len(rest) > 1 else "owner_action"
        reason_code = raw_reason[:40]
        if not reason_code or any(not (ch.isalnum() or ch in "_-") for ch in reason_code):
            await message.reply_text("❌ Use a short reason code containing letters, numbers, _ or - only.")
            return
        applied = await ban_service.ban_user(target_id, reason_code, actor_id=user.id)
        if not applied:
            await message.reply_text("❌ The configured main Owner cannot be banned.")
            return
        await audit.log("user_bot_banned", user.id, details={"target_telegram_id": target_id, "reason_code": reason_code})
        await message.reply_text(
            f"⛔ Bot access for <code>{target_id}</code> is now blocked. This action is persistent and can be reversed with /admin unban.",
            parse_mode="HTML",
        )
        return

    restored = await ban_service.unban_user(target_id, actor_id=user.id)
    if not restored:
        await message.reply_text("ℹ️ No active ban record exists for that user.")
        return
    await audit.log("user_bot_unbanned", user.id, details={"target_telegram_id": target_id})
    await message.reply_text(
        f"✅ Bot access for <code>{target_id}</code> has been restored.",
        parse_mode="HTML",
    )


async def _premiumemoji(update, context, rest):
    """Owner/admin panel for the persisted premium custom-emoji preference."""
    settings = context.bot_data.get("bot_settings")
    if settings is None:
        await update.message.reply_text("❌ Bot settings are not ready yet.")
        return

    if rest:
        choice = rest[0].lower()
        if choice not in {"on", "off"}:
            await update.message.reply_text("Usage: /admin premiumemoji [on|off]")
            return
        enabled = choice == "on"
        await settings.set_premium_emoji_enabled(enabled)
        audit = context.bot_data.get("audit_service")
        if audit:
            await audit.log("premium_emoji_enabled" if enabled else "premium_emoji_disabled", update.effective_user.id)

    await update.message.reply_text(
        _premiumemoji_panel_text(settings.premium_emoji_enabled),
        parse_mode="HTML",
        reply_markup=_premiumemoji_panel_keyboard(settings.premium_emoji_enabled),
    )


def _premiumemoji_panel_text(enabled: bool) -> str:
    state = "✅ ON" if enabled else "🚫 OFF"
    return (
        "🌟 <b>PREMIUM EMOJI SETTINGS</b>\n\n"
        f"Status: <b>{state}</b>\n"
        "When ON, configured Telegram custom emojis are used in supported messages and buttons.\n"
        "When OFF, the bot keeps the normal Unicode emojis.\n\n"
        "This setting is saved and survives bot restarts."
    )


def _premiumemoji_panel_keyboard(enabled: bool) -> InlineKeyboardMarkup:
    action = "off" if enabled else "on"
    label = "🚫 Turn OFF" if enabled else "✅ Turn ON"
    return InlineKeyboardMarkup([[_owner_button(label, f"admin_pemoji:{action}")]])


async def premium_emoji_toggle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Persist the custom-emoji preference; only bot admins may change it."""
    query = update.callback_query
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        await query.answer("❌ Only bot administrators can change this setting.", show_alert=True)
        return

    _, _, choice = (query.data or "").partition(":")
    if choice not in {"on", "off"}:
        await query.answer("Invalid setting action.", show_alert=True)
        return

    settings = context.bot_data.get("bot_settings")
    if settings is None:
        await query.answer("Settings are not ready yet.", show_alert=True)
        return

    enabled = choice == "on"
    await settings.set_premium_emoji_enabled(enabled)
    audit = context.bot_data.get("audit_service")
    if audit:
        await audit.log("premium_emoji_enabled" if enabled else "premium_emoji_disabled", update.effective_user.id)
    await query.edit_message_text(
        _premiumemoji_panel_text(enabled),
        parse_mode="HTML",
        reply_markup=_premiumemoji_panel_keyboard(enabled),
    )
    await query.answer("Premium emoji enabled." if enabled else "Premium emoji disabled.")


async def _community_rewards(update, context, rest):
    """Main-Owner-only editor for persistent community reward settings."""
    if update.effective_user is None or int(update.effective_user.id) != int(CONFIG.owner_id):
        await update.message.reply_text("Owner access only.")
        return
    if update.effective_chat is not None and update.effective_chat.type != "private":
        await update.message.reply_text("Open the reward settings in the bot's private chat.")
        return

    service = context.bot_data.get("community_service")
    if service is None:
        await update.message.reply_text("Community reward service is not ready.")
        return

    try:
        if rest:
            command = str(rest[0]).strip().lower()
            setting = None
            value = None
            mission_key = None

            if command in {"daily", "referral"} and len(rest) == 2:
                raw = str(rest[1]).strip().lower()
                if command == "daily":
                    setting = "daily_enabled" if raw in {"on", "off"} else "daily_reward"
                else:
                    setting = "referral_enabled" if raw in {"on", "off"} else "referral_reward"
                value = raw
            elif command == "mission" and len(rest) == 3:
                mission_key = str(rest[1]).strip().lower()
                raw = str(rest[2]).strip().lower()
                setting = "mission_enabled" if raw in {"on", "off"} else "mission_reward"
                value = raw
            elif command == "mission_label" and len(rest) >= 3:
                mission_key = str(rest[1]).strip().lower()
                setting = "mission_label"
                value = " ".join(rest[2:]).strip()
            elif command == "premium_day" and len(rest) == 2:
                setting, value = "premium_credits_per_day", rest[1]
            elif command == "max_days" and len(rest) == 2:
                setting, value = "premium_max_days", rest[1]
            else:
                await update.message.reply_text(
                    "Invalid reward-setting command. Use /admin rewards to view all supported commands."
                )
                return

            settings = await service.set_reward_setting(setting, value, mission_key)
            audit = context.bot_data.get("audit_service")
            if audit is not None:
                try:
                    await audit.log(
                        "community_reward_setting_changed",
                        int(update.effective_user.id),
                        details={
                            "setting": setting,
                            "mission_key": mission_key,
                            "value": value,
                        },
                    )
                except Exception:
                    # The configuration is already persisted; an audit mirror
                    # failure must not falsely report that the setting failed.
                    pass
            await update.message.reply_text(
                "Saved. The new reward configuration is active immediately and survives restarts.",
                parse_mode="HTML",
            )
        else:
            settings = await service.get_reward_settings()
    except ValueError as exc:
        await update.message.reply_text(f"Invalid value: {esc(str(exc))}")
        return
    except Exception:
        # Don't leak internal storage or config details into the chat.
        await update.message.reply_text("Could not update reward settings. No success was reported; check the bot audit/logs.")
        raise

    missions = settings["missions"]
    lines = [
        "✧ <b>COMMUNITY REWARDS & MISSIONS</b> ✧",
        "",
        f"Daily reward: <b>{settings['daily_reward']} credits</b> · {'ON' if settings['daily_enabled'] else 'OFF'}",
        f"Referral reward: <b>{settings['referral_reward']} credits</b> · {'ON' if settings['referral_enabled'] else 'OFF'}",
        f"Premium conversion: <b>{settings['premium_credits_per_day']} credits = 1 day</b>",
        f"Maximum request: <b>{settings['premium_max_days']} days</b>",
        "",
        "<b>Mission settings</b>",
    ]
    for key, item in missions.items():
        lines.append(
            f"• <code>{esc(key)}</code> — {esc(item['label'])}: "
            f"<b>{item['reward']} credits</b> · {'ON' if item['enabled'] else 'OFF'}"
        )
    lines.extend([
        "",
        "<b>Owner commands</b>",
        "<code>/admin rewards daily 15</code> or <code>daily off</code>",
        "<code>/admin rewards referral 30</code> or <code>referral off</code>",
        "<code>/admin rewards mission first_entry 35</code>",
        "<code>/admin rewards mission first_entry off</code>",
        "<code>/admin rewards mission_label first_entry Your label</code>",
        "<code>/admin rewards premium_day 120</code>",
        "<code>/admin rewards max_days 14</code>",
        "",
        "Mission keys: <code>first_entry</code>, <code>first_vote</code>, "
        "<code>first_giveaway</code>, <code>connect_channel</code>.",
        "Amounts must be whole numbers within safe limits. Settings are saved persistently.",
        "Turning referrals OFF blocks new attributions; already-attributed invitations may still qualify.",
        "Changing a reward affects future claims only; existing credit transactions and submitted requests are not rewritten.",
    ])
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def _overview(update, context):
    analytics: AnalyticsService = context.bot_data["analytics"]
    stats = await analytics.owner_overview()
    from utils.formatting import owner_overview_text
    await update.message.reply_text(owner_overview_text(stats), parse_mode="HTML")


async def _storage(update, context):
    storage = context.bot_data["storage"]
    h = storage.health()
    await update.message.reply_text(
        "🗄 <b>STORAGE</b>\n\n"
        f"Status: {h['status']}\n"
        f"Records: {h['records']}\n"
        f"Last successful write: {fmt_time(h['last_write_ok'])}\n"
        f"Consecutive failures: {h['consecutive_failures']}\n"
        f"Last error: {h['last_write_error'] or '—'}\n\n"
        f"<i>Note: Telegram message history cannot be auto-replayed by a bot "
        f"(no Bot API method for it). Recovery uses a local snapshot file — "
        f"see storage/telegram_storage.py for details.</i>",
        parse_mode="HTML",
    )


async def _ai(update, context):
    pool = context.bot_data["api_pool"]
    h = pool.health_report()
    lines = [
        "🤖 <b>AI SYSTEM</b>\n",
        f"Configured Keys: {h['configured_keys']}",
        f"Healthy: {h['healthy']}",
        f"Cooldown: {h['cooldown']}",
        f"Unhealthy: {h['unhealthy']}",
    ]
    # Flag keys in the wrong format (anything not shaped like a Groq
    # 'gsk_...' key) up front. These are guaranteed to 401 on every
    # chat-completions call regardless of health/cooldown state — this
    # line is what tells you *why* before you'd otherwise have to wait
    # for errors to accumulate.
    if h["wrong_format"]:
        lines.append(
            f"\n⚠️ <b>{h['wrong_format']}/{h['configured_keys']} key(s) are in the "
            f"wrong format</b> (expected Groq API keys starting with 'gsk_'). "
            f"These will never work — get a valid key at "
            f"https://console.groq.com/keys and replace it in Railway Variables."
        )
    # Show the actual error per key so a systemic problem (e.g. every
    # key rejected with the same auth error) is diagnosable from Telegram
    # itself, instead of just a healthy/unhealthy count that looks the same
    # whether one key is bad or all 40 are.
    failing = [k for k in h["keys"] if k["last_error"]]
    if failing:
        lines.append("\n<b>Recent errors:</b>")
        for k in failing[:10]:
            lines.append(f"• {k['label']}: {k['last_error'][:200]}")
        if len(failing) > 10:
            lines.append(f"…and {len(failing) - 10} more with errors.")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def _filter(update, context, rest):
    name_filter = context.bot_data["name_filter"]
    if not rest or rest[0] == "view":
        await update.message.reply_text(f"📝 Blocked terms: {name_filter.stats()['blocked_terms']}")
    elif rest[0] == "add" and len(rest) > 1:
        term = " ".join(rest[1:])
        name_filter.add(term)
        await update.message.reply_text(f"✅ Added '{term}' to blocked names.")
    elif rest[0] == "remove" and len(rest) > 1:
        term = " ".join(rest[1:])
        ok = name_filter.remove(term)
        await update.message.reply_text("✅ Removed." if ok else "Not found.")
    elif rest[0] == "reload":
        n = name_filter.reload()
        await update.message.reply_text(f"🔄 Reloaded. {n} terms active.")
    else:
        await update.message.reply_text(HELP, parse_mode="HTML")


async def _moderation(update, context, rest):
    """/admin moderation — owner on/off toggle for channel post-scanning
    (text + photo) in a specific managed channel. Separate from, and
    never affects, the always-on free AI name-moderation applied to
    every giveaway entry name."""
    moderation = context.bot_data.get("channel_moderation")
    records = context.bot_data["records"]
    if moderation is None:
        await update.message.reply_text("❌ Channel moderation isn't configured on this bot.")
        return

    if not rest:
        lines = ["🛡 <b>CHANNEL MODERATION (post scanning)</b>\n"]
        if CONFIG.voting_channel:
            target = CONFIG.voting_channel
            chat_id_arg = int(target) if target.lstrip("-").isdigit() else target
            try:
                chat = await context.bot.get_chat(chat_id_arg)
                enabled = await moderation.is_moderation_enabled(chat.id)
                state = "✅ on" if enabled else "🚫 off"
                lines.append(f"• <code>bootstrap</code> ({esc(CONFIG.voting_channel)}) — {state}")
            except TelegramError:
                lines.append(f"• <code>bootstrap</code> ({esc(CONFIG.voting_channel)}) — could not resolve right now")
        channels = await records.list("CHANNEL", status="active")
        if not channels:
            lines.append("No connected channels yet.")
        for c in channels:
            enabled = await moderation.is_moderation_enabled(c.data["chat_id"])
            state = "✅ on" if enabled else "🚫 off"
            handle = c.data.get("username")
            ref = f"@{handle}" if handle else str(c.data["chat_id"])
            lines.append(f"• <code>{esc(ref)}</code> — {state}")
        lines.append(
            "\nToggle: <code>/admin moderation bootstrap on|off</code> or "
            "<code>/admin moderation &lt;chat_id|@handle&gt; on|off</code>"
        )
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    if len(rest) < 2 or rest[1].lower() not in ("on", "off"):
        await update.message.reply_text(HELP, parse_mode="HTML")
        return

    ref, choice = rest[0], rest[1].lower()
    enabled = choice == "on"

    if ref.lower() == "bootstrap":
        if not CONFIG.voting_channel:
            await update.message.reply_text("❌ No bootstrap channel is configured (CONFIG.voting_channel is empty).")
            return
        target = CONFIG.voting_channel
        chat_id_arg = int(target) if target.lstrip("-").isdigit() else target
        try:
            chat = await context.bot.get_chat(chat_id_arg)
        except TelegramError:
            await update.message.reply_text("❌ Could not resolve the bootstrap channel right now.")
            return
        ok = await moderation.set_moderation_enabled(chat.id, enabled, is_bootstrap=True)
    else:
        chat_id_arg: int | str = int(ref) if ref.lstrip("-").isdigit() else ref
        try:
            chat = await context.bot.get_chat(chat_id_arg)
        except TelegramError:
            await update.message.reply_text(f"❌ Could not resolve '{esc(ref)}'.", parse_mode="HTML")
            return
        # is_bootstrap=False here is deliberate — see the BUG FIX note on
        # set_moderation_enabled. Only the literal "bootstrap" keyword
        # above may touch the global bootstrap setting; any other ref
        # must be a real connected CHANNEL or this reports failure below
        # instead of silently changing bootstrap's setting.
        ok = await moderation.set_moderation_enabled(chat.id, enabled, is_bootstrap=False)

    if not ok:
        await update.message.reply_text(
            f"❌ '{esc(ref)}' isn't a connected/managed channel.", parse_mode="HTML"
        )
        return

    state = "enabled ✅" if enabled else "disabled 🚫"
    await update.message.reply_text(
        f"Channel post scanning {state} for {esc(ref)}.\n\n"
        f"ℹ️ This never affects the separate AI name check applied to every "
        f"giveaway entry — that stays on for everyone and can't be switched off.",
        parse_mode="HTML",
    )


async def _channels(update, context):
    """Show live Bot membership for every channel/chat ID known to local records."""
    if update.effective_chat.type != "private":
        await update.message.reply_text("🔒 Run this inventory in the Bot's private chat.")
        return

    records = context.bot_data.get("records")
    if records is None:
        await update.message.reply_text("❌ Storage is not initialized; channel inventory is unavailable.")
        return

    try:
        record_groups = {
            record_type: await records.list(record_type)
            for record_type in ("TRACKED_CHAT", "CHANNEL", "GIVEAWAY", "MODERATION_ALERT")
        }
        inventory = await inspect_known_channels(context.bot, record_groups, CONFIG)
    except Exception as exc:
        await update.message.reply_text(
            f"❌ Channel inventory failed safely ({esc(type(exc).__name__)}). No data was changed."
        )
        return

    counts = {
        status: sum(1 for item in inventory if item["status"] == status)
        for status in ("ADMIN", "MEMBER", "REMOVED", "UNKNOWN")
    }
    header = (
        "📡 <b>ZEVIX BOT · CHANNEL INVENTORY</b>\n\n"
        f"Known chats: <b>{len(inventory)}</b>\n"
        f"👑 Admin: <b>{counts['ADMIN']}</b> · "
        f"Member: <b>{counts['MEMBER']}</b>\n"
        f"⛔ Removed: <b>{counts['REMOVED']}</b> · "
        f"❔ Unknown: <b>{counts['UNKNOWN']}</b>\n\n"
        "<i>Live check of IDs found in tracking, connected-channel, giveaway and moderation records.</i>\n"
    )
    if not inventory:
        await update.message.reply_text(
            header
            + "\nNo known channel IDs were found. Telegram's Bot API cannot discover "
            "channels that were never recorded; this is not a global Telegram account list.",
            parse_mode="HTML",
        )
        return

    priority = {"ADMIN": 0, "MEMBER": 1, "UNKNOWN": 2, "REMOVED": 3}
    inventory.sort(key=lambda item: (
        priority.get(item["status"], 9),
        (item.get("title") or item.get("username") or item["chat_ref"]).casefold(),
    ))

    page_size = 10
    pages = [inventory[i:i + page_size] for i in range(0, len(inventory), page_size)]
    for page_number, page in enumerate(pages, start=1):
        lines = []
        for item in page:
            if item.get("username"):
                label = "@" + item["username"].lstrip("@")
            else:
                label = item.get("title") or item["chat_ref"]
            status = item["status"]
            icon = {"ADMIN": "👑", "MEMBER": "✅", "REMOVED": "⛔", "UNKNOWN": "❔"}.get(status, "❔")
            sources = ", ".join(item["sources"])
            detail = f" · <code>{esc(item['detail'])}</code>" if item.get("detail") else ""
            lines.append(
                f"{icon} <b>{esc(label[:100])}</b> — <b>{status}</b>\n"
                f"   <code>{esc(item['chat_ref'])}</code> · {esc(sources)}{detail}"
            )
        page_header = header if page_number == 1 else (
            f"📡 <b>ZEVIX BOT · CHANNEL INVENTORY ({page_number}/{len(pages)})</b>\n\n"
        )
        footer = (
            "\n\n<i>UNKNOWN means Telegram did not confirm the status; it is not counted as removed.</i>\n"
            "<i>Only known IDs can be checked. Never-recorded channels require a separate account-level scan.</i>"
        ) if page_number == len(pages) else f"\n\n<i>Page {page_number}/{len(pages)}</i>"
        await update.message.reply_text(
            page_header + "\n\n".join(lines) + footer,
            parse_mode="HTML",
        )
        if page_number < len(pages):
            await asyncio.sleep(0.15)


async def _plan(update, context, rest):
    premium: PremiumService = context.bot_data["premium_service"]
    if not rest:
        await update.message.reply_text(HELP, parse_mode="HTML")
        return

    action = rest[0]

    if action == "create":
        raw = " ".join(rest[1:])
        parts = [p.strip() for p in raw.split("|")]
        if len(parts) < 4:
            await update.message.reply_text("Usage: /admin plan create <plan_id> | <name> | <days> | <price_inr>")
            return
        plan_id, name, days_raw, price_raw = parts[:4]
        if await premium.get_plan(plan_id) is not None:
            await update.message.reply_text(
                f"❌ A plan with id '{esc(plan_id)}' already exists. Remove it first "
                f"(<code>/admin plan remove {esc(plan_id)}</code>) or pick a different id.",
                parse_mode="HTML",
            )
            return
        try:
            days, price = int(days_raw), int(price_raw)
        except ValueError:
            await update.message.reply_text("❌ days and price_inr must be numbers.")
            return
        await premium.create_plan(update.effective_user.id, plan_id, name, days, price)
        await update.message.reply_text(f"✅ Plan '{name}' created: ₹{price} / {days} days.")

    elif action == "list":
        plans = await premium.list_all_plans()
        if not plans:
            await update.message.reply_text("No Premium plans configured yet. Add one with /admin plan create.")
            return
        lines = ["💎 <b>PREMIUM PLANS</b>\n"]
        for p in plans:
            status = "✅ active" if p.data.get("active") else "🚫 removed"
            lines.append(
                f"• <code>{esc(p.data.get('plan_id'))}</code> — {esc(p.data.get('name'))} "
                f"— ₹{p.data.get('price_inr')} / {p.data.get('duration_days')} days — {status}"
            )
        lines.append("\nRemove one: <code>/admin plan remove &lt;plan_id&gt;</code>")
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")

    elif action == "remove":
        if len(rest) < 2:
            await update.message.reply_text("Usage: /admin plan remove <plan_id>")
            return
        plan_id = rest[1]
        plan = await premium.get_plan(plan_id)
        if plan is None:
            await update.message.reply_text(f"❌ No plan found with id '{esc(plan_id)}'.", parse_mode="HTML")
            return
        if not plan.data.get("active"):
            await update.message.reply_text(f"ℹ️ Plan '{esc(plan_id)}' is already removed.", parse_mode="HTML")
            return
        await premium.remove_plan(update.effective_user.id, plan_id)
        await update.message.reply_text(
            f"✅ Plan '{esc(plan_id)}' removed — it will no longer appear in /plans. "
            f"Anyone already on it keeps their remaining time.",
            parse_mode="HTML",
        )

    else:
        await update.message.reply_text(HELP, parse_mode="HTML")


async def _premium(update, context, rest):
    premium: PremiumService = context.bot_data["premium_service"]
    if len(rest) < 2:
        await update.message.reply_text(HELP, parse_mode="HTML")
        return
    action = rest[0]
    try:
        user_id = int(rest[1])
    except ValueError:
        await update.message.reply_text("❌ user_id must be numeric.")
        return

    if action == "grant":
        if len(rest) < 3:
            await update.message.reply_text("Usage: /admin premium grant <user_id> <days>")
            return
        try:
            days = int(rest[2])
        except ValueError:
            await update.message.reply_text("❌ days must be numeric.")
            return
        _, prev, new = await premium.activate_or_extend(user_id, update.effective_user.id, days, source="owner_grant")
        await update.message.reply_text(f"✅ Granted {days} days. New expiry: {fmt_time(new)}")
    elif action == "revoke":
        await premium.revoke(user_id, update.effective_user.id, reason="owner_revoke")
        await update.message.reply_text("✅ Premium revoked.")
    else:
        await update.message.reply_text(HELP, parse_mode="HTML")


async def _payadmin(update, context, rest):
    if not CONFIG.payments_enabled:
        await update.message.reply_text("💳 Payment Admin controls are disabled while payments are OFF.")
        return
    permissions: Permissions = context.bot_data["permissions"]
    if len(rest) < 2:
        await update.message.reply_text(HELP, parse_mode="HTML")
        return
    action, user_id_raw = rest[0], rest[1]
    try:
        user_id = int(user_id_raw)
    except ValueError:
        await update.message.reply_text("❌ user_id must be numeric.")
        return
    if action == "add":
        permissions.grant_payment_admin(user_id)
        await permissions.persist_payment_admin_grant(user_id)
        await context.bot_data["audit_service"].log("payment_admin_granted", update.effective_user.id, details={"user_id": user_id})
        await update.message.reply_text(f"✅ {user_id} is now a Payment Admin.")
    elif action == "remove":
        permissions.revoke_payment_admin(user_id)
        await permissions.persist_payment_admin_revoke(user_id)
        await context.bot_data["audit_service"].log("payment_admin_revoked", update.effective_user.id, details={"user_id": user_id})
        await update.message.reply_text(f"✅ {user_id} removed as Payment Admin.")
    else:
        await update.message.reply_text(HELP, parse_mode="HTML")


async def _admins(update, context, rest):
    """/admin admins add|remove|list <user_id> — grants/revokes access to
    the /admin panel itself. This is a distinct, more powerful role than
    Payment Admin (_payadmin above): a granted Bot Admin can use every
    /admin sub-command (overview, storage, ai, filter, moderation, plan,
    premium, payadmin, banner, paymentqr, transactions, audit) exactly
    like the main admin — EXCEPT this one. Managing the admin list itself
    (add/remove) is restricted to the main admin ONLY, so a granted admin
    can never create more admins, remove other admins, or remove the main
    admin. `list` is viewable by any admin for transparency.

    The main admin (CONFIG.owner_id, from the code/env) can never be
    removed — and not merely by a check here that could be missed
    elsewhere: they are never actually stored in permissions.bot_admin_ids
    at all (Permissions.is_owner/is_bot_admin checks CONFIG.owner_id
    directly), so "removing" them isn't structurally possible. The
    refusal below exists purely to give a clear answer instead of a
    silent no-op if someone tries.
    """
    permissions: Permissions = context.bot_data["permissions"]
    actor_id = update.effective_user.id

    if not rest:
        await update.message.reply_text(HELP, parse_mode="HTML")
        return
    action = rest[0].lower()

    if action == "list":
        lines = [
            "👑 <b>ADMIN LIST</b>\n",
            f"👑 <code>{CONFIG.owner_id}</code> — Main Admin (permanent, from code/env)",
        ]
        for uid in sorted(permissions.bot_admin_ids):
            lines.append(f"🛡 <code>{uid}</code> — Admin")
        if not permissions.bot_admin_ids:
            lines.append("\n(No additional admins granted yet — use /admin admins add <user_id>.)")
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    # add/remove are main-admin-only — a granted admin can use the rest of
    # /admin but can never expand or shrink who else can.
    if not permissions.is_owner(actor_id):
        await update.message.reply_text("❌ Only the main admin can manage the admin list.")
        return

    if len(rest) < 2:
        await update.message.reply_text(HELP, parse_mode="HTML")
        return
    try:
        user_id = int(rest[1])
    except ValueError:
        await update.message.reply_text("❌ user_id must be numeric.")
        return

    audit: AuditService = context.bot_data["audit_service"]

    if action == "add":
        if permissions.is_owner(user_id):
            await update.message.reply_text("ℹ️ That's already the main admin.")
            return
        permissions.grant_bot_admin(user_id)
        await permissions.persist_bot_admin_grant(user_id)
        await audit.log("bot_admin_granted", actor_id, details={"user_id": user_id})
        await update.message.reply_text(f"✅ {user_id} can now use /admin.")
    elif action == "remove":
        if permissions.is_owner(user_id):
            await update.message.reply_text("❌ The main admin cannot be removed.")
            return
        permissions.revoke_bot_admin(user_id)
        await permissions.persist_bot_admin_revoke(user_id)
        await audit.log("bot_admin_revoked", actor_id, details={"user_id": user_id})
        await update.message.reply_text(f"✅ {user_id} can no longer use /admin.")
    else:
        await update.message.reply_text(HELP, parse_mode="HTML")


async def _audit(update, context):
    audit: AuditService = context.bot_data["audit_service"]
    logs = await audit.global_log(limit=15)
    if not logs:
        await update.message.reply_text("No audit events yet.")
        return
    lines = ["📜 <b>RECENT AUDIT EVENTS</b>\n"]
    for a in reversed(logs):
        lines.append(f"• {fmt_time(a.created_at)} — {a.data.get('action')} (actor {a.data.get('actor_id')})")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def _security_audit(update, context):
    audit: AuditService = context.bot_data["audit_service"]
    logs = await audit.security_log(limit=25)
    if not logs:
        await update.message.reply_text("No security/admin events recorded yet.")
        return
    lines = ["🔐 <b>SECURITY & ADMIN AUDIT</b>\n"]
    for rec in reversed(logs):
        action = esc(rec.data.get("action", "unknown"))
        actor = rec.data.get("actor_id", "—")
        giveaway_id = rec.data.get("giveaway_id")
        suffix = f" · giveaway <code>{esc(giveaway_id)}</code>" if giveaway_id else ""
        lines.append(f"• {fmt_time(rec.created_at)} — <b>{action}</b> · actor <code>{esc(actor)}</code>{suffix}")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def _moderation_review_dashboard(update, context):
    records = context.bot_data["records"]
    pending = await records.list("PARTICIPANT", status="pending_review")
    pending = sorted(pending, key=lambda rec: rec.created_at, reverse=True)
    if not pending:
        await update.message.reply_text("🛡 <b>MODERATION REVIEW</b>\n\nNo pending participant entries.", parse_mode="HTML")
        return
    await update.message.reply_text(
        f"🛡 <b>MODERATION REVIEW</b>\n\nPending entries: <b>{len(pending)}</b>\n"
        "Submitted names are hidden in this global dashboard. Use the assigned giveaway review chat for full review context.",
        parse_mode="HTML",
    )
    for rec in pending[:10]:
        giveaway = await records.get(rec.data.get("giveaway_id", ""))
        title = giveaway.data.get("title", "Unknown giveaway") if giveaway else "Unknown giveaway"
        card = (
            "🛡 <b>ENTRY NEEDS REVIEW</b>\n\n"
            f"🎁 Giveaway: <b>{esc(title)}</b>\n"
            f"🧾 Giveaway ID: <code>{esc(rec.data.get('giveaway_id', ''))}</code>\n"
            f"👤 User ID: <code>{esc(rec.data.get('telegram_id', ''))}</code>\n"
            f"📄 Entry: <code>{esc(rec.id)}</code>\n"
            "📝 Submitted display name: [hidden in global admin dashboard]"
        )
        await update.message.reply_text(card, parse_mode="HTML", reply_markup=review_buttons(rec.id))


async def _analytics_dashboard(update, context, rest):
    days = 30
    if rest:
        try:
            days = max(1, min(365, int(rest[0])))
        except ValueError:
            await update.message.reply_text("Usage: /admin analytics [1-365 days]")
            return
    analytics: AnalyticsService = context.bot_data["analytics"]
    stats = await analytics.global_analytics(days)
    lines = [
        f"📊 <b>GIVEAWAY ANALYTICS — LAST {stats['days']} DAYS</b>\n",
        f"Giveaways: <b>{stats['giveaways']}</b> (active {stats['active_giveaways']} · ended {stats['ended_giveaways']})",
        f"Participants: <b>{stats['participants']}</b> (approved {stats['approved_participants']} · pending {stats['pending_participants']} · rejected {stats['rejected_participants']})",
        f"Votes: <b>{stats['valid_votes']}</b> valid · {stats['deducted_votes']} deducted · {stats['manual_votes']} manual",
        "\n<b>Top giveaways</b>",
    ]
    if not stats["top_giveaways"]:
        lines.append("No giveaway activity in this period.")
    for row in stats["top_giveaways"]:
        lines.append(
            f"• {esc(row['title'])} — {row['valid_votes']} votes · {row['participants']} participants · {esc(row['state'])}"
        )
    lines.append("\nUse <code>/admin analytics 7</code> for the last 7 days or a value up to 365.")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def _health_dashboard(update, context):
    monitor = context.bot_data.get("health_monitor")
    if monitor is None:
        await update.message.reply_text("VPS health monitoring is disabled or not configured.")
        return
    metrics = monitor.snapshot()
    memory = "n/a" if metrics["memory_percent"] is None else f"{metrics['memory_percent']}%"
    load = "n/a" if metrics["load_per_core"] is None else str(metrics["load_per_core"])
    lines = [
        "🖥 <b>VPS HEALTH</b>\n",
        f"Memory used: <b>{memory}</b>",
        f"Disk used: <b>{metrics['disk_percent']}%</b>",
        f"Disk free: <b>{metrics['disk_free_bytes'] // (1024 ** 3)} GiB</b>",
        f"Load per effective CPU (5m): <b>{load}</b>",
        f"Load per effective CPU (1m): <b>{metrics.get('load_1m_per_core', 'n/a')}</b>",
        f"Effective CPU capacity: <b>{metrics.get('effective_cpu_capacity', metrics['cpu_count'])}</b>",
        f"Host-visible CPU count: <b>{metrics['cpu_count']}</b>",
        f"Alerts: <b>{', '.join(metrics['alerts']) if metrics['alerts'] else 'none'}</b>",
    ]
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")




async def _admin_chats(update, context):
    """Re-check every chat ID already known from tracked chats, channels or giveaways."""
    from handlers.chat_tracking import refresh_known_chat_inventory

    rows = await refresh_known_chat_inventory(context.bot, context.bot_data["records"])
    if not rows:
        await update.message.reply_text(
            "📡 <b>KNOWN CHAT INVENTORY</b>\n\nNo chat IDs are recorded yet. "
            "The Bot API cannot enumerate chats it joined before tracking was enabled.",
            parse_mode="HTML",
        )
        return
    lines = [
        "📡 <b>KNOWN CHAT INVENTORY</b>",
        f"Re-checked known IDs: <b>{len(rows)}</b>",
        "<i>Only IDs already present in ZEVIX records can be checked.</i>", "",
    ]
    for row in rows[:40]:
        state = row["bot_status"] if row["inventory_status"] == "verified" else "unverified · API lookup failed"
        lines.append(
            f"• <b>{esc(row['title'])}</b> ({esc(row['chat_type'])})\n"
            f"  ID: <code>{esc(row['chat_id'])}</code> · Bot: <code>{esc(state)}</code>\n"
            f"  Source: {esc(', '.join(row['source_types']))}"
        )
    if len(rows) > 40:
        lines.append(f"\n…and {len(rows) - 40} more known chats.")
    lines.append(
        "\nTelegram does not provide a list of every past chat. "
        "Unknown pre-tracking chats require an older backup or their chat IDs."
    )
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


def _broadcast_audience(users):
    """Return one current, DM-eligible record per user plus accurate skip counts."""
    latest: dict[int, object] = {}
    for record in users:
        try:
            uid = int(record.data.get("user_id") or 0)
        except (TypeError, ValueError):
            continue
        if uid <= 0:
            continue
        previous = latest.get(uid)
        if previous is None or record.created_at >= previous.created_at:
            latest[uid] = record
    eligible, opted_out, unreachable = [], 0, 0
    for _uid, record in sorted(latest.items()):
        if record.data.get("broadcast_opt_out"):
            opted_out += 1
        elif record.data.get("broadcast_unreachable"):
            unreachable += 1
        else:
            eligible.append(record)
    return eligible, {
        "recorded": len(latest), "eligible": len(eligible),
        "opted_out": opted_out, "unreachable": unreachable,
    }


async def _admin_broadcast_audience(update, context):
    users = await context.bot_data["records"].list("BOT_USER")
    _eligible, counts = _broadcast_audience(users)
    await update.message.reply_text(
        "📢 <b>BROADCAST AUDIENCE</b>\n\n"
        f"Recorded private /start users: <b>{counts['recorded']}</b>\n"
        f"Currently eligible: <b>{counts['eligible']}</b>\n"
        f"Opted out: <b>{counts['opted_out']}</b>\n"
        f"Blocked/unreachable (persistently skipped): <b>{counts['unreachable']}</b>\n\n"
        "Only private chats that have started the Bot are tracked. If older audience records are missing, "
        "restore the older valid backup; Telegram cannot enumerate missing users.",
        parse_mode="HTML",
    )


async def _backup_dashboard(update, context, rest):
    backup = context.bot_data.get("backup_service")
    if backup is None:
        await update.message.reply_text("Encrypted backup service is not initialized.")
        return
    if rest and rest[0].lower() == "merge":
        permissions: Permissions = context.bot_data["permissions"]
        if not permissions.is_owner(update.effective_user.id):
            await update.message.reply_text("❌ Only the main Owner can merge a legacy backup.")
            return
        if update.effective_chat.type != "private":
            await update.message.reply_text("❌ Arm the bulk merge in the Bot's private chat.")
            return
        if not backup.enabled:
            await update.message.reply_text("❌ Bulk merge requires BACKUP_ENCRYPTION_KEY to be configured.")
            return
        context.user_data["awaiting_bulk_backup_merge"] = True
        await update.message.reply_text(
            "🔐 <b>LEGACY BULK MERGE ARMED</b>\n\n"
            "Run the local ZEVIX recovery scanner with <code>--send</code>. It reads all old storage-channel backups and STORAGE_RECORD history using your own Telegram account session, then sends numbered encrypted parts (16 MiB each).\n\n"
            "The Bot waits until every part arrives, validates the complete bundle, then merges without replacing the Railway snapshot. Existing active-giveaway data is protected.",
            parse_mode="HTML",
        )
        return
    if rest and rest[0].lower() == "restore":
        permissions: Permissions = context.bot_data["permissions"]
        if not permissions.is_owner(update.effective_user.id):
            await update.message.reply_text("❌ Only the main Owner can restore a backup.")
            return
        if update.effective_chat.type != "private":
            await update.message.reply_text("❌ Start this restore process in the bot's private chat.")
            return
        if not backup.enabled:
            await update.message.reply_text("❌ Restore is unavailable until BACKUP_ENCRYPTION_KEY is configured.")
            return
        context.user_data["awaiting_backup_restore"] = True
        await update.message.reply_text(
            "🔐 <b>BACKUP RESTORE ARMED</b>\n\n"
            "Now forward the latest <code>zevix_snapshot_*.fernet</code> file "
            "from the configured private storage channel to this bot.\n\n"
            "Only the main Owner can complete this action. The current snapshot "
            "will be preserved before the imported snapshot replaces it.",
            parse_mode="HTML",
        )
        return
    status = backup.status()
    if rest and rest[0].lower() == "now":
        if not backup.enabled:
            await update.message.reply_text(
                "🔐 Encrypted backups are not enabled. Set BACKUP_ENCRYPTION_KEY in .env first. "
                "Generate one with: <code>python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\"</code>",
                parse_mode="HTML",
            )
            return
        try:
            result = await backup.create_backup(upload_to_telegram=True)
            await context.bot_data["audit_service"].log(
                "backup_created", update.effective_user.id,
                details={"filename": result["filename"], "remote_uploaded": result["remote_uploaded"]},
            )
            await update.message.reply_text(
                f"✅ Encrypted backup created: <code>{esc(result['filename'])}</code>\n"
                f"Telegram storage copy: {'uploaded' if result['remote_uploaded'] else 'not uploaded'}\n"
                "Keep the encryption key somewhere safe outside this VPS.",
                parse_mode="HTML",
            )
        except Exception as exc:
            await update.message.reply_text(f"❌ Backup failed: {esc(type(exc).__name__)}")
        return
    state = "✅ enabled" if status["enabled"] else f"🚫 disabled ({esc(status['reason'] or 'not configured')})"
    await update.message.reply_text(
        "🔐 <b>ENCRYPTED BACKUP</b>\n\n"
        f"Status: {state}\nBackups on disk: {status['backup_count']}\n"
        f"Latest: {esc(status['latest_backup'] or 'none')}\n"
        f"Directory: <code>{esc(status['backup_dir'])}</code>\n\n"
        "Create one now: <code>/admin backup now</code>\n"
        "Restore from the storage channel: <code>/admin backup restore</code> (main Owner only).\n"
        "The encrypted copy is also uploaded to the private storage chat when Telegram accepts it.",
        parse_mode="HTML",
    )


async def _maintenance_toggle(update, context, rest):
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_owner(update.effective_user.id):
        await update.message.reply_text("❌ Only the main owner can change maintenance mode.")
        return
    settings = context.bot_data.get("bot_settings")
    if settings is None:
        await update.message.reply_text("Bot settings are not ready yet.")
        return
    if not rest:
        state = "ON" if settings.maintenance_enabled else "OFF"
        await update.message.reply_text(f"Maintenance mode is currently {state}. Use /admin maintenance on|off.")
        return
    choice = rest[0].lower()
    if choice not in {"on", "off"}:
        await update.message.reply_text("Usage: /admin maintenance on|off")
        return
    enabled = choice == "on"
    await settings.set_maintenance_enabled(enabled)
    await context.bot_data["audit_service"].log(
        "maintenance_mode_enabled" if enabled else "maintenance_mode_disabled",
        update.effective_user.id,
    )
    await update.message.reply_text(
        (
            "🛠 <b>Maintenance mode is ON.</b> New giveaway setup and configuration "
            "actions are paused. Existing giveaways remain live: joins, Force Join "
            "verification, votes, standings, host dashboards and auto-end jobs continue. "
            "Turn it OFF after the update with <code>/admin maintenance off</code>."
        )
        if enabled else
        "✅ <b>Maintenance mode is OFF.</b> New setup and configuration actions have resumed.",
        parse_mode="HTML",
    )


async def _transactions(update, context, rest):
    if not CONFIG.payments_enabled:
        await update.message.reply_text("💳 Payments are disabled. No new transactions can be submitted or reviewed.")
        return
    """Spec section 55: owner transaction dashboard — pending/approved/
    rejected counts, total verified INR, search by user/reference."""
    payment_service = context.bot_data["payment_service"]
    records = context.bot_data["records"]

    if rest and rest[0] == "user" and len(rest) > 1:
        try:
            user_id = int(rest[1])
        except ValueError:
            await update.message.reply_text("❌ user_id must be numeric.")
            return
        history = await payment_service.user_history(user_id)
        if not history:
            await update.message.reply_text(f"No transactions for user {user_id}.")
            return
        lines = [f"💰 <b>TRANSACTIONS — user {user_id}</b>\n"]
        for p in sorted(history, key=lambda r: r.created_at):
            lines.append(
                f"• {fmt_time(p.created_at)} — {p.data.get('plan_id')} — ₹{p.data.get('amount_inr')} — {p.status.upper()}"
            )
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    if rest and rest[0] == "ref" and len(rest) > 1:
        reference = " ".join(rest[1:])
        matches = await records.find("PREMIUM_PAYMENT", reference=reference)
        if not matches:
            await update.message.reply_text(f"No payment found with reference '{reference}'.")
            return
        lines = [f"🔎 <b>PAYMENTS matching '{reference}'</b>\n"]
        for p in matches:
            lines.append(
                f"• user {p.data.get('user_id')} — ₹{p.data.get('amount_inr')} — {p.status.upper()} — {fmt_time(p.created_at)}"
            )
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    all_payments = await records.list("PREMIUM_PAYMENT")
    pending = [p for p in all_payments if p.status == "pending"]
    approved = [p for p in all_payments if p.status == "approved"]
    rejected = [p for p in all_payments if p.status == "rejected"]
    total_verified_inr = sum(p.data.get("amount_inr", 0) for p in approved)

    plan_counts: dict[str, int] = {}
    for p in approved:
        plan_id = p.data.get("plan_id", "unknown")
        plan_counts[plan_id] = plan_counts.get(plan_id, 0) + 1
    popular = sorted(plan_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]

    renewals = await records.list("PREMIUM_TRANSACTION")
    renewal_count = sum(1 for t in renewals if t.data.get("previous_expiry"))

    lines = [
        "💰 <b>TRANSACTIONS</b>\n",
        f"Pending: {len(pending)}",
        f"Approved: {len(approved)}",
        f"Rejected: {len(rejected)}",
        f"Total verified: ₹{total_verified_inr}",
        f"Renewals: {renewal_count}",
        "",
        "Popular plans:",
    ]
    for plan_id, count in popular:
        lines.append(f"  • {plan_id}: {count}")
    lines.append("")
    lines.append("Search: <code>/admin transactions user &lt;id&gt;</code> or <code>/admin transactions ref &lt;reference&gt;</code>")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def _get_or_build_lookup_service(context) -> VoterLookupService:
    """The lookup service isn't wired into bot_data at startup by every
    caller of this module's tests, so build it on demand from the
    already-shared RecordManager rather than requiring every test/caller
    to know about it — no duplicate storage, just a thin stateless
    wrapper over the same records."""
    service = context.bot_data.get("voter_lookup_service")
    if service is not None:
        return service
    return VoterLookupService(context.bot_data["records"])


async def _render_voter_lookup(user_id: int, page: int, context) -> tuple[str, InlineKeyboardMarkup | None]:
    """Shared by the command, the awaiting-text flow, and the Prev/Next
    callback — one place decides not-found vs. paginated profile text."""
    lookup = await _get_or_build_lookup_service(context)
    profile = await lookup.lookup(user_id)
    if profile is None:
        return user_not_found_text(user_id), None

    total_pages = max(1, (len(profile["history"]) + USER_LOOKUP_PAGE_SIZE - 1) // USER_LOOKUP_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    return user_voting_details_text(profile, page, total_pages), user_voting_details_keyboard(user_id, page, total_pages)


async def _voters(update, context, rest):
    """/admin voters <user_id> — owner-only, global (every giveaway)
    "search by Telegram User ID" lookup: groups every vote this person
    has ever cast into one profile + paginated history, instead of the
    old flat per-giveaway voter list.

    With no user_id given, arms the same awaiting-input flow the 🔎 New
    Search button uses, so an admin can just type the ID next."""
    if not rest:
        clear_awaiting_states(context.user_data)
        context.user_data["awaiting_user_vote_lookup"] = True
        await update.message.reply_text(
            "✏️ Send the <b>Telegram User ID</b> to look up their voting history "
            "across every giveaway, or use <code>/admin voters &lt;user_id&gt;</code>.",
            parse_mode="HTML",
        )
        return

    ok, user_id, _err = validate_telegram_id(rest[0])
    if not ok:
        await update.message.reply_text(invalid_user_id_text(), parse_mode="HTML")
        return

    text, keyboard = await _render_voter_lookup(user_id, page=1, context=context)
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=keyboard)


async def handle_user_vote_lookup_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Returns True if this text message was consumed as a Telegram user
    ID for the owner-only 🔎 Search Voting Details by User ID flow."""
    if not context.user_data.get("awaiting_user_vote_lookup"):
        return False

    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        context.user_data.pop("awaiting_user_vote_lookup", None)
        return False

    ok, user_id, _err = validate_telegram_id(update.message.text)
    if not ok:
        await update.message.reply_text(f"{invalid_user_id_text()} Try again.", parse_mode="HTML")
        return True

    context.user_data.pop("awaiting_user_vote_lookup", None)
    text, keyboard = await _render_voter_lookup(user_id, page=1, context=context)
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=keyboard)
    return True


async def voter_lookup_start_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """🔎 New Search button on the paginated lookup screen — re-arms the
    awaiting-input flow in place rather than making the admin retype the
    command."""
    query = update.callback_query
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        await query.answer("❌ Not authorized.", show_alert=True)
        return
    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_user_vote_lookup"] = True
    await safe_edit(
        query,
        "✏️ Send the <b>Telegram User ID</b> to look up their voting history across every giveaway.",
        parse_mode="HTML",
        reply_markup=user_lookup_start_keyboard(),
    )
    await query.answer()


async def voter_lookup_page_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """◀️ Prev / Next ▶️ on the paginated lookup screen — edits the
    existing message in place, same pattern as the host dashboard's
    voting-details pager."""
    query = update.callback_query
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        await query.answer("❌ Not authorized.", show_alert=True)
        return

    _, args = decode(query.data)
    try:
        user_id = int(args[0])
        page = int(args[1]) if len(args) > 1 else 1
    except (IndexError, ValueError):
        await query.answer("Unknown request.", show_alert=True)
        return

    text, keyboard = await _render_voter_lookup(user_id, page=page, context=context)
    await safe_edit(query, text, parse_mode="HTML", reply_markup=keyboard)
    await query.answer()


async def _banner_start(update, context):
    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_banner_photo"] = True
    await update.message.reply_text(
        "📸 Send the banner photo now — it becomes the image shown on /start for everyone."
    )


async def handle_banner_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Returns True if this photo was consumed as a new welcome banner."""
    if not context.user_data.get("awaiting_banner_photo"):
        return False
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        # Defense in depth: only an admin could have set this flag via
        # /admin banner in the first place, but never trust state alone.
        context.user_data.pop("awaiting_banner_photo", None)
        return False

    file_id = update.message.photo[-1].file_id
    records = context.bot_data["records"]
    existing = await records.find_one("CONFIG", key="welcome_banner")
    if existing:
        await records.update(existing.id, data={"file_id": file_id})
    else:
        await records.save("CONFIG", {"key": "welcome_banner", "file_id": file_id})

    context.user_data.pop("awaiting_banner_photo", None)
    await update.message.reply_text("✅ Welcome banner updated. Try /start to see it.")
    return True


async def _paymentqr_start(update, context):
    if not CONFIG.payments_enabled:
        await update.message.reply_text("💳 Payment QR setup is disabled while payments are OFF.")
        return
    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_payment_qr_photo"] = True
    await update.message.reply_text(
        "📸 Send the payment QR code photo now — it will be shown to everyone "
        "buying Premium, alongside your payment instructions."
    )


async def handle_payment_qr_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Returns True if this photo was consumed as a new payment QR code."""
    if not CONFIG.payments_enabled:
        context.user_data.pop("awaiting_payment_qr_photo", None)
        return False
    if not context.user_data.get("awaiting_payment_qr_photo"):
        return False
    permissions: Permissions = context.bot_data["permissions"]
    if not permissions.is_bot_admin(update.effective_user.id):
        # Defense in depth: only an admin could have set this flag via
        # /admin paymentqr in the first place, but never trust state alone.
        context.user_data.pop("awaiting_payment_qr_photo", None)
        return False

    file_id = update.message.photo[-1].file_id
    records = context.bot_data["records"]
    existing = await records.find_one("CONFIG", key="payment_qr")
    if existing:
        await records.update(existing.id, data={"file_id": file_id})
    else:
        await records.save("CONFIG", {"key": "payment_qr", "file_id": file_id})

    context.user_data.pop("awaiting_payment_qr_photo", None)
    await update.message.reply_text("✅ Payment QR updated. It will now show at checkout.")
    return True


# ----------------------------------------------------------------------
# Broadcast — private-chat users who have not blocked/opted out.
# ----------------------------------------------------------------------
_BROADCAST_SEND_DELAY = 0.05


async def broadcast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != CONFIG.owner_id:
        await update.message.reply_text("❌ Unknown command.")
        return
    target = update.message.reply_to_message
    if target is None:
        await update.message.reply_text(
            "📢 Send or forward the content first, then reply to it with /broadcast.\n\n"
            "Only users who started the Bot in a private chat and have not opted out "
            "or been marked blocked/unreachable will receive it."
        )
        return

    records = context.bot_data["records"]
    audit: AuditService = context.bot_data["audit_service"]
    users = await records.list("BOT_USER")
    targets, audience = _broadcast_audience(users)
    if not targets:
        await update.message.reply_text(
            "No eligible recipients. "
            f"Recorded: {audience['recorded']} · opted out: {audience['opted_out']} · "
            f"blocked/unreachable: {audience['unreachable']}."
        )
        return

    status = await update.message.reply_text(
        f"📢 Broadcasting to {len(targets)} eligible user(s)... 0 delivered."
    )
    sent = newly_unreachable = other_failed = 0
    for index, record in enumerate(targets, start=1):
        uid = int(record.data["user_id"])
        delivered = False
        last_error = ""
        for attempt in range(2):
            try:
                await context.bot.copy_message(
                    chat_id=uid, from_chat_id=target.chat_id, message_id=target.message_id,
                )
                delivered = True
                break
            except RetryAfter as exc:
                if attempt == 0:
                    await asyncio.sleep(float(exc.retry_after) + 0.5)
                    continue
                last_error = "rate_limited_after_retry"
            except Forbidden:
                last_error = "forbidden_unreachable"
                await records.update(record.id, data={
                    "broadcast_unreachable": True,
                    "broadcast_unreachable_at": time.time(),
                    "broadcast_last_error": last_error,
                })
                newly_unreachable += 1
                break
            except BadRequest:
                last_error = "bad_request"
                other_failed += 1
                break
            except TelegramError as exc:
                last_error = type(exc).__name__
                other_failed += 1
                break
        if delivered:
            sent += 1
            await records.update(record.id, data={
                "last_broadcast_sent_at": time.time(), "broadcast_last_error": "",
            })
        elif last_error == "rate_limited_after_retry":
            other_failed += 1
            await records.update(record.id, data={"broadcast_last_error": last_error})

        if index % 25 == 0 or index == len(targets):
            try:
                await status.edit_text(
                    f"📢 Broadcasting... {sent} delivered · {index}/{len(targets)} processed."
                )
            except TelegramError:
                pass
        await asyncio.sleep(_BROADCAST_SEND_DELAY)

    await status.edit_text(
        "📢 <b>BROADCAST COMPLETE</b>\n\n"
        f"✅ Delivered: {sent}\n"
        f"🚫 Newly blocked/unreachable: {newly_unreachable}\n"
        f"⏭ Previously blocked/unreachable skipped: {audience['unreachable']}\n"
        f"🔕 Opted out skipped: {audience['opted_out']}\n"
        f"❌ Other failures: {other_failed}\n"
        f"👥 Eligible at start: {len(targets)}",
        parse_mode="HTML",
    )
    await audit.log(
        "broadcast_sent", update.effective_user.id,
        details={
            "sent": sent, "newly_unreachable": newly_unreachable,
            "skipped_unreachable": audience["unreachable"],
            "opted_out": audience["opted_out"], "other_failed": other_failed,
            "total_eligible": len(targets),
        },
    )
