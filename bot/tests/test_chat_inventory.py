from __future__ import annotations

from types import SimpleNamespace

import pytest

from handlers.chat_tracking import refresh_known_chat_inventory


@pytest.mark.asyncio
async def test_known_chat_inventory_rechecks_saved_channel_and_giveaway_ids(records):
    await records.save(
        "CHANNEL",
        {"chat_id": -10071001, "title": "Connected Channel", "owner_id": 7001},
        record_id="channel-record",
    )
    await records.save(
        "GIVEAWAY",
        {"channel_id": -10071002, "title": "Old Giveaway", "state": "ENDED"},
        record_id="giveaway-record",
    )

    bot = SimpleNamespace(id=999)
    chats = {
        -10071001: SimpleNamespace(id=-10071001, type="channel", title="Connected Channel", username="connected"),
        -10071002: SimpleNamespace(id=-10071002, type="supergroup", title="Old Giveaway Chat", username=None),
    }
    async def get_chat(chat_id):
        return chats[chat_id]
    async def get_chat_member(chat_id, user_id):
        assert user_id == bot.id
        return SimpleNamespace(
            status="administrator",
            can_post_messages=True,
            can_edit_messages=True,
            can_manage_chat=True,
        )
    async def get_count(chat_id):
        return 120
    bot.get_chat = get_chat
    bot.get_chat_member = get_chat_member
    bot.get_chat_member_count = get_count

    rows = await refresh_known_chat_inventory(bot, records)

    assert {row["chat_id"] for row in rows} == {"-10071001", "-10071002"}
    assert all(row["inventory_status"] == "verified" for row in rows)
    assert all(row["bot_status"] == "administrator" for row in rows)
    channel_record = await records.find_one("TRACKED_CHAT", chat_id="-10071001")
    giveaway_record = await records.find_one("TRACKED_CHAT", chat_id="-10071002")
    assert channel_record.data["source_types"] == ["connected-channel"]
    assert giveaway_record.data["source_types"] == ["giveaway"]
    assert giveaway_record.data["member_count"] == 120
    assert channel_record.status == "active"


@pytest.mark.asyncio
async def test_inventory_api_error_does_not_mark_previously_active_chat_removed(records):
    from telegram.error import Forbidden

    existing, _ = await records.save_if_unique(
        "TRACKED_CHAT",
        {"chat_id": "-10071003"},
        {
            "chat_id": "-10071003",
            "title": "Temporary API Error",
            "chat_type": "group",
            "bot_status": "administrator",
            "bot_is_present": True,
        },
        status="active",
    )
    bot = SimpleNamespace(id=999)
    async def get_chat(_chat_id):
        raise Forbidden("temporary lookup failure")
    bot.get_chat = get_chat

    rows = await refresh_known_chat_inventory(bot, records)
    current = await records.get(existing.id)

    assert rows[0]["inventory_status"] == "unverified"
    assert current.status == "active"
    assert current.data["inventory_status"] == "unverified"
