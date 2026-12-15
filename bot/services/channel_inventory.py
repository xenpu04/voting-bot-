"""Read-only inventory of Telegram chats the bot has previously observed.

The Bot API cannot enumerate every chat a bot belongs to. This module
collects channel IDs already present in the application's records and then
asks Telegram for the bot's current status in each known chat.
"""
from __future__ import annotations

import asyncio
from typing import Any

from telegram.error import TelegramError


def _chat_ref(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    ref = str(value).strip()
    return ref or None


def _api_chat_id(ref: str) -> int | str:
    return int(ref) if ref.lstrip("-").isdigit() else ref


def _candidate_key(ref: str) -> str:
    return ref.casefold() if ref.startswith("@") else ref


def collect_channel_candidates(record_groups: dict[str, list], config: Any) -> list[dict[str, Any]]:
    """Collect unique chat references from all durable sources available locally."""
    candidates: dict[str, dict[str, Any]] = {}

    def add(value: Any, *, title: Any = None, username: Any = None, source: str) -> None:
        ref = _chat_ref(value)
        if ref is None:
            return
        key = _candidate_key(ref)
        item = candidates.setdefault(key, {
            "chat_ref": ref,
            "title": None,
            "username": None,
            "sources": set(),
        })
        clean_title = str(title).strip() if title else ""
        clean_username = str(username).strip().lstrip("@") if username else ""
        if clean_title and not item["title"]:
            item["title"] = clean_title[:160]
        if clean_username and not item["username"]:
            item["username"] = clean_username[:64]
        item["sources"].add(source)

    add(getattr(config, "voting_channel", None), source="bootstrap")
    add(getattr(config, "required_channel", None), source="default vote gate")

    for record in record_groups.get("TRACKED_CHAT", []):
        data = record.data or {}
        add(
            data.get("chat_id"),
            title=data.get("title"),
            username=data.get("username"),
            source="membership tracking",
        )

    for record in record_groups.get("CHANNEL", []):
        data = record.data or {}
        add(
            data.get("chat_id"),
            title=data.get("title") or data.get("name"),
            username=data.get("username"),
            source="connected channel",
        )

    for record in record_groups.get("GIVEAWAY", []):
        data = record.data or {}
        add(data.get("channel_id"), title=data.get("title"), source="giveaway channel")
        for required in data.get("required_channels") or []:
            if isinstance(required, dict):
                add(
                    required.get("chat_id") or required.get("channel_id") or required.get("id"),
                    title=required.get("title") or required.get("name"),
                    username=required.get("username"),
                    source="giveaway requirement",
                )
            else:
                add(required, source="giveaway requirement")

    for record in record_groups.get("MODERATION_ALERT", []):
        data = record.data or {}
        add(data.get("chat_id"), title=data.get("chat_title"), username=data.get("username"), source="moderation history")

    # Stable ordering makes reports predictable and tests deterministic.
    return [
        {
            **item,
            "sources": sorted(item["sources"]),
        }
        for _key, item in sorted(candidates.items(), key=lambda pair: pair[0])
    ]


def _membership_status(member: Any) -> str:
    raw = getattr(member, "status", "unknown")
    status = str(getattr(raw, "value", raw)).lower().split(".")[-1]
    if status in {"administrator", "creator"}:
        return "ADMIN"
    if status == "member":
        return "MEMBER"
    if status == "restricted":
        return "MEMBER" if bool(getattr(member, "is_member", False)) else "REMOVED"
    if status in {"left", "kicked"}:
        return "REMOVED"
    return "UNKNOWN"


async def inspect_known_channels(bot: Any, record_groups: dict[str, list], config: Any) -> list[dict[str, Any]]:
    """Live-check each known chat with bounded concurrency and no state writes."""
    candidates = collect_channel_candidates(record_groups, config)
    if not candidates:
        return []

    bot_id = getattr(bot, "id", None)
    if bot_id is None:
        me = await bot.get_me()
        bot_id = me.id

    semaphore = asyncio.Semaphore(4)

    async def inspect(candidate: dict[str, Any]) -> dict[str, Any]:
        result = dict(candidate)
        result["status"] = "UNKNOWN"
        result["detail"] = None
        async with semaphore:
            try:
                member = await bot.get_chat_member(
                    chat_id=_api_chat_id(candidate["chat_ref"]),
                    user_id=int(bot_id),
                )
                result["status"] = _membership_status(member)
            except TelegramError as exc:
                # An API error can mean inaccessible chat, stale username, or
                # lost permissions. Do not mislabel it as a confirmed removal.
                result["detail"] = type(exc).__name__
            except Exception as exc:
                result["detail"] = type(exc).__name__
        return result

    return await asyncio.gather(*(inspect(candidate) for candidate in candidates))
