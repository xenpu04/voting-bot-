from __future__ import annotations

from types import SimpleNamespace

import pytest

from handlers import owner


class ReplyMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, parse_mode=None):
        self.replies.append((text, parse_mode))


class FakePermissions:
    def __init__(self, *, is_owner):
        self._is_owner = is_owner

    def is_bot_admin(self, user_id):
        return True

    def is_owner(self, user_id):
        return self._is_owner


@pytest.mark.asyncio
async def test_admin_channels_lists_all_known_sources_with_live_status(records, monkeypatch):
    monkeypatch.setattr(
        owner,
        "CONFIG",
        SimpleNamespace(voting_channel="-10091001", required_channel="-10091002"),
    )
    await records.save(
        "TRACKED_CHAT",
        {"chat_id": "-10091003", "title": "Previously tracked"},
        status="active",
    )
    await records.save(
        "CHANNEL",
        {"chat_id": "-10091004", "title": "Connected channel", "username": "connected"},
        status="active",
    )
    await records.save(
        "GIVEAWAY",
        {"channel_id": "-10091005", "required_channels": ["-10091006"], "title": "Current campaign"},
        status="ACTIVE",
    )

    class FakeBot:
        id = 777001

        async def get_chat_member(self, chat_id, user_id):
            assert user_id == self.id
            statuses = {
                -10091001: "administrator",
                -10091002: "member",
                -10091003: "kicked",
                -10091004: "administrator",
                -10091005: "member",
                -10091006: "left",
            }
            return SimpleNamespace(status=statuses[chat_id])

    message = ReplyMessage()
    update = SimpleNamespace(
        message=message,
        effective_chat=SimpleNamespace(type="private"),
    )
    context = SimpleNamespace(bot=FakeBot(), bot_data={"records": records})

    await owner._channels(update, context)

    report = "\n".join(text for text, _mode in message.replies)
    assert "Known chats: <b>6</b>" in report
    assert "Admin: <b>2</b>" in report
    assert "Member: <b>2</b>" in report
    assert "Removed: <b>2</b>" in report
    for chat_id in ("-10091001", "-10091002", "-10091003", "-10091004", "-10091005", "-10091006"):
        assert chat_id in report
    assert "@connected" in report


@pytest.mark.asyncio
async def test_admin_channels_is_main_owner_only(monkeypatch):
    message = ReplyMessage()
    update = SimpleNamespace(
        message=message,
        effective_user=SimpleNamespace(id=222),
        effective_chat=SimpleNamespace(type="private"),
    )
    permissions = FakePermissions(is_owner=False)
    context = SimpleNamespace(bot_data={"permissions": permissions})

    await owner.admin_cmd(
        SimpleNamespace(
            message=message,
            effective_user=update.effective_user,
            effective_chat=update.effective_chat,
        ),
        SimpleNamespace(
            bot_data=context.bot_data,
            args=["channels"],
        ),
    )

    assert "Only the main Owner" in message.replies[0][0]
