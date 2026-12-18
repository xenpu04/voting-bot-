from __future__ import annotations

from types import SimpleNamespace

import pytest
from telegram.error import Forbidden

from handlers import owner as owner_handlers
from handlers import start as start_handlers


def _user_record(uid, *, opt_out=False, unreachable=False, created_at=1):
    return SimpleNamespace(
        id=f"bot-user-{uid}",
        created_at=created_at,
        data={
            "user_id": uid,
            "broadcast_opt_out": opt_out,
            "broadcast_unreachable": unreachable,
        },
    )


def test_broadcast_audience_excludes_opted_out_and_unreachable_users():
    records = [
        _user_record(1),
        _user_record(2, opt_out=True),
        _user_record(3, unreachable=True),
        _user_record(4),
    ]
    eligible, counts = owner_handlers._broadcast_audience(records)
    assert [record.data["user_id"] for record in eligible] == [1, 4]
    assert counts == {"recorded": 4, "eligible": 2, "opted_out": 1, "unreachable": 1}


class FakeStatus:
    def __init__(self):
        self.edits = []
    async def edit_text(self, text, **kwargs):
        self.edits.append(text)


class FakeMessage:
    def __init__(self):
        self.reply_to_message = SimpleNamespace(chat_id=-1001, message_id=88)
        self.status = FakeStatus()
        self.replies = []
    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        return self.status


class FakeBot:
    def __init__(self):
        self.copy_calls = 0
    async def copy_message(self, **kwargs):
        self.copy_calls += 1
        raise Forbidden("bot was blocked by the user")


@pytest.mark.asyncio
async def test_forbidden_broadcast_recipient_is_persistently_skipped(records, audit, monkeypatch):
    monkeypatch.setattr(owner_handlers, "CONFIG", SimpleNamespace(owner_id=9999))
    record = await records.save(
        "BOT_USER", {"user_id": 12345, "username": "test"}, status="active"
    )
    bot = FakeBot()
    message = FakeMessage()
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=9999),
        message=message,
    )
    context = SimpleNamespace(
        bot=bot,
        bot_data={"records": records, "audit_service": audit},
    )

    await owner_handlers.broadcast_cmd(update, context)
    stored = await records.get(record.id)
    assert stored.data["broadcast_unreachable"] is True
    assert bot.copy_calls == 1

    await owner_handlers.broadcast_cmd(update, context)
    assert bot.copy_calls == 1
    assert any("No eligible recipients" in text for text in message.replies)


@pytest.mark.asyncio
async def test_stop_and_start_broadcast_commands_respect_user_choice(records):
    record = await records.save(
        "BOT_USER",
        {"user_id": 555, "broadcast_opt_out": False},
        status="active",
    )
    message = SimpleNamespace(replies=[])
    async def reply_text(text, **kwargs):
        message.replies.append(text)
    message.reply_text = reply_text
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=555),
        effective_chat=SimpleNamespace(type="private"),
        effective_message=message,
    )
    context = SimpleNamespace(bot_data={"records": records})

    await start_handlers.stop_broadcast_cmd(update, context)
    assert (await records.get(record.id)).data["broadcast_opt_out"] is True
    await start_handlers.start_broadcast_cmd(update, context)
    current = await records.get(record.id)
    assert current.data["broadcast_opt_out"] is False
    assert len(message.replies) == 2
