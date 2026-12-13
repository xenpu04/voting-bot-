from __future__ import annotations

from types import SimpleNamespace

import pytest

from handlers.chat_tracking import track_my_chat_member


class FakeCreatorSync:
    def __init__(self):
        self.records = []

    async def enqueue_tracked_chat(self, record):
        self.records.append(record)


def make_update(chat_id, chat_type, old_status, new_status, **permissions):
    chat = SimpleNamespace(id=chat_id, type=chat_type, title="Observed Test Chat", username="observed_test")
    old = SimpleNamespace(status=old_status)
    new = SimpleNamespace(status=new_status, **permissions)
    actor = SimpleNamespace(id=10001)
    event = SimpleNamespace(chat=chat, old_chat_member=old, new_chat_member=new, from_user=actor)
    return SimpleNamespace(my_chat_member=event, effective_user=actor)


@pytest.mark.asyncio
async def test_added_chat_is_saved_and_projected(records, fake_bot):
    async def member_count(chat_id):
        assert chat_id == -10090001
        return 345
    fake_bot.get_chat_member_count = member_count
    sync = FakeCreatorSync()
    context = SimpleNamespace(bot=fake_bot, bot_data={"records": records, "creator_sync": sync, "owner_id": 55555})

    update = make_update(
        -10090001, "supergroup", "left", "administrator",
        can_manage_chat=True, can_invite_users=True, can_pin_messages=True,
    )
    await track_my_chat_member(update, context)

    rec = await records.find_one("TRACKED_CHAT", chat_id="-10090001")
    assert rec is not None
    assert rec.status == "active"
    assert rec.data["bot_is_admin"] is True
    assert rec.data["member_count"] == 345
    assert rec.data["permissions"]["can_invite_users"] is True
    assert len(sync.records) == 1
    assert sync.records[0].id == rec.id


@pytest.mark.asyncio
async def test_lost_admin_rights_updates_record_and_alerts_owner(records, fake_bot):
    async def member_count(chat_id):
        return 77
    fake_bot.get_chat_member_count = member_count
    existing, _ = await records.save_if_unique(
        "TRACKED_CHAT", {"chat_id": "-10090002"},
        {"chat_id": "-10090002", "title": "Observed Test Chat", "chat_type": "group", "bot_status": "administrator", "bot_is_present": True, "bot_is_admin": True, "permissions": {"can_manage_chat": True}},
        status="active",
    )
    sync = FakeCreatorSync()
    context = SimpleNamespace(bot=fake_bot, bot_data={"records": records, "creator_sync": sync, "owner_id": 55555})

    update = make_update(-10090002, "group", "administrator", "member")
    await track_my_chat_member(update, context)

    refreshed = await records.get(existing.id)
    assert refreshed.data["bot_is_admin"] is False
    assert refreshed.status == "active"
    assert sync.records
    assert any("BOT ADMIN RIGHTS LOST" in message for _chat_id, message in fake_bot.sent)


@pytest.mark.asyncio
async def test_removed_chat_is_marked_removed_and_owner_is_alerted(records, fake_bot):
    existing, _ = await records.save_if_unique(
        "TRACKED_CHAT", {"chat_id": "-10090003"},
        {"chat_id": "-10090003", "title": "Removed Test Chat", "chat_type": "channel", "bot_status": "administrator", "bot_is_present": True, "bot_is_admin": True, "permissions": {}},
        status="active",
    )
    sync = FakeCreatorSync()
    context = SimpleNamespace(bot=fake_bot, bot_data={"records": records, "creator_sync": sync, "owner_id": 55555})

    update = make_update(-10090003, "channel", "administrator", "kicked")
    await track_my_chat_member(update, context)

    refreshed = await records.get(existing.id)
    assert refreshed.status == "removed"
    assert refreshed.data["bot_is_present"] is False
    assert any("BOT REMOVED FROM CHAT" in message for _chat_id, message in fake_bot.sent)
