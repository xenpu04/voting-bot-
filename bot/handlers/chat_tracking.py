"""Track the Telegram Bot's own presence and permissions in observed chats.

This handler intentionally consumes only my_chat_member updates. It records
where the Bot has actually been added and alerts the configured owner when
its membership or administrator permissions are lost. It does not attempt
to enumerate Telegram groups or arbitrary chat members.
"""
from __future__ import annotations

import logging
import time
from telegram import Update
from telegram.ext import ContextTypes
from telegram.error import TelegramError

from utils.formatting import esc
from config import CONFIG
from services.membership_service import chat_member_is_active, get_vote_required_channels

logger = logging.getLogger("chat_tracking")

PRESENT_STATUSES = {"member", "administrator", "creator"}
ADMIN_STATUSES = {"administrator", "creator"}
PERMISSION_FIELDS = (
    "can_manage_chat",
    "can_change_info",
    "can_post_messages",
    "can_edit_messages",
    "can_delete_messages",
    "can_invite_users",
    "can_send_welcome_messages",
    "can_restrict_members",
    "can_pin_messages",
    "can_manage_topics",
    "can_promote_members",
    "can_manage_video_chats",
    "can_send_messages",
    "can_send_photos",
    "can_send_videos",
    "can_send_documents",
)


def _status(member) -> str:
    value = getattr(member, "status", "unknown")
    return str(getattr(value, "value", value)).lower().split(".")[-1]


async def track_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Persist the Bot's own chat status and sync a compact inventory to Creator."""
    event = update.my_chat_member
    if event is None:
        return

    chat = event.chat
    old_member = event.old_chat_member
    new_member = event.new_chat_member
    old_status = _status(old_member)
    new_status = _status(new_member)
    is_present = new_status in PRESENT_STATUSES
    is_admin = new_status in ADMIN_STATUSES
    actor = getattr(event, "from_user", None) or update.effective_user

    permissions = {
        field: bool(getattr(new_member, field, False))
        for field in PERMISSION_FIELDS
        if hasattr(new_member, field)
    }
    member_count = None
    if is_present:
        try:
            member_count = await context.bot.get_chat_member_count(chat.id)
        except TelegramError as exc:
            logger.info("Could not read member count for observed chat %s: %s", chat.id, exc)

    chat_data = {
        "chat_id": str(chat.id),
        "chat_type": str(chat.type),
        "title": str(getattr(chat, "title", None) or getattr(chat, "username", None) or chat.id)[:160],
        "username": getattr(chat, "username", None),
        "bot_status": new_status,
        "bot_is_present": is_present,
        "bot_is_admin": is_admin,
        "member_count": member_count,
        "permissions": permissions,
        "last_observed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "last_actor_telegram_user_id": int(actor.id) if actor is not None else None,
    }
    record_status = "active" if is_present else "removed"
    records = context.bot_data["records"]
    existing = await records.find_one("TRACKED_CHAT", chat_id=str(chat.id))

    if existing is None:
        record, _created = await records.save_if_unique(
            "TRACKED_CHAT",
            {"chat_id": str(chat.id)},
            chat_data,
            status=record_status,
        )
    else:
        record = await records.update(existing.id, data=chat_data, status=record_status)

    creator_sync = context.bot_data.get("creator_sync")
    if creator_sync is not None and record is not None:
        try:
            await creator_sync.enqueue_tracked_chat(record)
        except Exception:
            logger.exception("Could not queue observed-chat projection for %s", chat.id)

    lost_admin = old_status in ADMIN_STATUSES and not is_admin
    removed = old_status in PRESENT_STATUSES and not is_present
    added_without_admin = old_status not in PRESENT_STATUSES and is_present and not is_admin

    if removed or lost_admin or added_without_admin:
        owner_id = context.bot_data.get("owner_id")
        if owner_id:
            if removed:
                heading = "BOT REMOVED FROM CHAT"
                detail = f"The Bot's new membership status is <code>{esc(new_status)}</code>."
            elif lost_admin:
                heading = "BOT ADMIN RIGHTS LOST"
                detail = f"The Bot is still present, but its new status is <code>{esc(new_status)}</code>."
            else:
                heading = "BOT ADDED WITHOUT ADMIN RIGHTS"
                detail = "The Bot can observe this chat but may not be able to manage or publish there."
            try:
                await context.bot.send_message(
                    chat_id=int(owner_id),
                    text=(
                        f"⚠️ <b>{heading}</b>\n\n"
                        f"<b>Chat:</b> {esc(chat_data['title'])}\n"
                        f"<b>Type:</b> {esc(chat_data['chat_type'])}\n"
                        f"<b>Chat ID:</b> <code>{esc(chat_data['chat_id'])}</code>\n"
                        f"<b>Bot status:</b> <code>{esc(new_status)}</code>\n"
                        f"{detail}"
                    ),
                    parse_mode="HTML",
                )
            except TelegramError as exc:
                logger.info("Could not send observed-chat alert to Owner: %s", exc)



async def track_chat_join_request(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """DM users privately while a Telegram join request is still pending.

    Telegram exposes a temporary user_chat_id for five minutes. This route
    can send a real private message without requiring the user to /start.
    """
    event = getattr(update, "chat_join_request", None)
    if event is None:
        return

    welcome_service = context.bot_data.get("join_welcome_service")
    user = getattr(event, "from_user", None)
    user_chat_id = getattr(event, "user_chat_id", None)
    if welcome_service is None or user is None or user_chat_id is None:
        return

    force_join_refs = [CONFIG.required_channel]
    giveaway_service = context.bot_data.get("giveaway_service")
    if giveaway_service is not None:
        try:
            for campaign in await giveaway_service.list_active():
                required = campaign.data.get("required_channels") or []
                if isinstance(required, (str, int)):
                    required = [required]
                force_join_refs.extend(required)
        except Exception:
            logger.exception("Could not load campaign Force-Join targets for join-request welcome")

    try:
        if await welcome_service.is_target_chat(event.chat, force_join_refs):
            await welcome_service.send_for_join_request(
                user, event.chat, int(user_chat_id),
                event_id=str(getattr(update, "update_id", "")),
            )
    except Exception:
        logger.exception(
            "Could not process join-request welcome for user %s",
            getattr(user, "id", "unknown"),
        )



async def refresh_known_chat_inventory(bot, records) -> list[dict]:
    """Re-check chat IDs already known from tracked chats, channels and giveaways.

    Telegram has no Bot API method to enumerate every chat the Bot ever joined.
    """
    sources: dict[str, set[str]] = {}

    def add_source(raw_chat_id, source: str) -> None:
        if raw_chat_id is None:
            return
        key = str(raw_chat_id).strip()
        if key:
            sources.setdefault(key, set()).add(source)

    for record in await records.list("TRACKED_CHAT"):
        add_source(record.data.get("chat_id"), "tracked")
    for record in await records.list("CHANNEL"):
        add_source(record.data.get("chat_id"), "connected-channel")
    for record in await records.list("GIVEAWAY"):
        add_source(record.data.get("channel_id"), "giveaway")

    rows: list[dict] = []
    for raw_chat_id, source_types in sorted(sources.items()):
        existing = await records.find_one("TRACKED_CHAT", chat_id=raw_chat_id)
        chat_arg = int(raw_chat_id) if raw_chat_id.lstrip("-").isdigit() else raw_chat_id
        try:
            chat = await bot.get_chat(chat_arg)
        except TelegramError as exc:
            title = (existing.data.get("title") if existing else raw_chat_id) or raw_chat_id
            data = {
                "chat_id": raw_chat_id, "title": title,
                "chat_type": existing.data.get("chat_type", "unknown") if existing else "unknown",
                "source_types": sorted(source_types), "inventory_status": "unverified",
                "last_inventory_check_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "last_inventory_error": type(exc).__name__,
            }
            if existing:
                await records.update(existing.id, data=data)
                record_status = existing.status
            else:
                await records.save_if_unique("TRACKED_CHAT", {"chat_id": raw_chat_id}, data, status="unverified")
                record_status = "unverified"
            rows.append({
                "chat_id": raw_chat_id, "title": title,
                "chat_type": data["chat_type"],
                "bot_status": existing.data.get("bot_status", "unknown") if existing else "unknown",
                "record_status": record_status, "inventory_status": "unverified",
                "source_types": sorted(source_types),
            })
            continue

        try:
            member = await bot.get_chat_member(chat.id, bot.id)
            status = _status(member)
            present = status in PRESENT_STATUSES
            is_admin = status in ADMIN_STATUSES
            permissions = {
                field: bool(getattr(member, field, False))
                for field in PERMISSION_FIELDS if hasattr(member, field)
            }
        except TelegramError as exc:
            title = str(getattr(chat, "title", None) or getattr(chat, "username", None) or chat.id)[:160]
            data = {
                "chat_id": str(chat.id), "title": title, "chat_type": str(chat.type),
                "username": getattr(chat, "username", None),
                "source_types": sorted(source_types), "inventory_status": "unverified",
                "last_inventory_check_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "last_inventory_error": type(exc).__name__,
            }
            if existing:
                await records.update(existing.id, data=data)
                record_status = existing.status
            else:
                await records.save_if_unique("TRACKED_CHAT", {"chat_id": str(chat.id)}, data, status="unverified")
                record_status = "unverified"
            rows.append({
                "chat_id": str(chat.id), "title": title, "chat_type": str(chat.type),
                "bot_status": existing.data.get("bot_status", "unknown") if existing else "unknown",
                "record_status": record_status, "inventory_status": "unverified",
                "source_types": sorted(source_types),
            })
            continue

        member_count = None
        if present and str(chat.type) != "private":
            try:
                member_count = await bot.get_chat_member_count(chat.id)
            except TelegramError:
                pass
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        title = str(getattr(chat, "title", None) or getattr(chat, "username", None) or chat.id)[:160]
        data = {
            "chat_id": str(chat.id), "chat_type": str(chat.type), "title": title,
            "username": getattr(chat, "username", None), "bot_status": status,
            "bot_is_present": present, "bot_is_admin": is_admin, "member_count": member_count,
            "permissions": permissions, "source_types": sorted(source_types),
            "inventory_status": "verified", "last_inventory_check_at": now,
            "last_observed_at": now, "last_inventory_error": "",
        }
        record_status = "active" if present else "removed"
        if existing:
            await records.update(existing.id, data=data, status=record_status)
        else:
            await records.save_if_unique("TRACKED_CHAT", {"chat_id": str(chat.id)}, data, status=record_status)
        rows.append({
            "chat_id": str(chat.id), "title": title, "chat_type": str(chat.type),
            "bot_status": status, "record_status": record_status,
            "inventory_status": "verified", "source_types": sorted(source_types),
        })
    return rows


async def track_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """React to a voter's join/leave event in a required channel.

    Telegram sends chat_member updates only when the Bot is an administrator
    in that chat and the update type is subscribed. Polling remains as a
    fallback for gaps or channels where an update was not delivered.
    """
    event = update.chat_member
    if event is None:
        return

    old_member = event.old_chat_member
    new_member = event.new_chat_member
    voter = getattr(new_member, "user", None)
    if voter is None:
        return

    old_is_member = chat_member_is_active(old_member)
    new_is_member = chat_member_is_active(new_member)
    if old_is_member == new_is_member:
        return

    voter_id = int(voter.id)
    chat_id = event.chat.id
    vote_service = context.bot_data.get("vote_service")
    giveaway_service = context.bot_data.get("giveaway_service")
    membership_service = context.bot_data.get("membership_service")
    notifications = context.bot_data.get("notifications")
    contestant_service = context.bot_data.get("contestant_service")

    # Welcome DMs are only for actual Force-Join channels/groups. The
    # giveaway destination channel is deliberately excluded: joining a
    # voting channel alone must not trigger a Force-Join welcome.
    if not old_is_member and new_is_member:
        welcome_service = context.bot_data.get("join_welcome_service")
        if welcome_service is not None:
            force_join_refs = [CONFIG.required_channel]
            if giveaway_service is not None:
                try:
                    for active_campaign in await giveaway_service.list_active():
                        required = active_campaign.data.get("required_channels") or []
                        if isinstance(required, (str, int)):
                            required = [required]
                        force_join_refs.extend(required)
                except Exception:
                    logger.exception("Could not load campaign Force-Join targets for welcome DM")
            try:
                if await welcome_service.is_target_chat(event.chat, force_join_refs):
                    await welcome_service.send_for_join(
                        voter, event.chat, event_id=str(getattr(update, "update_id", ""))
                    )
            except Exception:
                # A welcome-DM failure must never stop vote membership reconciliation.
                logger.exception("Could not process Force-Join welcome for user %s", voter_id)

    if not all((vote_service, giveaway_service, membership_service)):
        return

    try:
        active_giveaways = await giveaway_service.list_active()
    except Exception:
        logger.exception("Could not load active giveaways for membership change")
        return

    for giveaway in active_giveaways:
        required = get_vote_required_channels(giveaway, CONFIG.required_channel)
        if not any(str(channel) == str(chat_id) for channel in required):
            continue

        try:
            async with vote_service.membership_reconcile_lock(giveaway.id, voter_id):
                votes = await vote_service.records.find(
                    "VOTE", giveaway_id=giveaway.id, voter_id=voter_id
                )
                pending_votes = [v for v in votes if v.status in {"valid", "deducted"}]
                if not pending_votes:
                    continue

                # Re-check every required channel. Leaving one gate is enough to
                # invalidate the vote; rejoining restores it only after all gates
                # are satisfied again.
                membership_status, _details = await membership_service.check_membership_of_all(
                    voter_id, required
                )
                if membership_status == "unknown":
                    continue

                for vote in pending_votes:
                    participant_id = str(vote.data.get("participant_id") or "")
                    changed = None
                    if vote.status == "valid" and membership_status == "not_member":
                        changed = await vote_service.deduct_for_membership_leave(
                            giveaway.id, voter_id, participant_id
                        )
                    elif vote.status == "deducted" and membership_status == "member":
                        changed = await vote_service.restore_after_membership_rejoin(
                            giveaway.id, voter_id, participant_id
                        )
                    if changed is None:
                        continue

                    if contestant_service is not None:
                        try:
                            await contestant_service.refresh_card(context.bot, participant_id)
                        except Exception:
                            logger.warning("Could not refresh vote card after membership change")
                    participant = await vote_service.records.get(participant_id)
                    if participant is not None and notifications is not None:
                        try:
                            contestant_id = int(participant.data.get("telegram_id") or 0)
                            if contestant_id:
                                title = str(giveaway.data.get("title") or "Giveaway")
                                if changed.status == "deducted":
                                    await notifications.vote_deducted(contestant_id, title)
                                else:
                                    await notifications.vote_restored(contestant_id, title)
                        except Exception:
                            logger.warning("Could not notify contestant about membership vote change")
        except Exception as exc:
            logger.warning(
                "Could not reconcile vote membership for giveaway %s, voter %s: %s",
                giveaway.id, voter_id, type(exc).__name__,
            )
            continue
