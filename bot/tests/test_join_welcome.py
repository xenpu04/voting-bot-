from __future__ import annotations

from types import SimpleNamespace

import pytest
from telegram.error import Forbidden

from services.join_welcome_service import JoinWelcomeError, JoinWelcomeService


class FakeWelcomeBot:
    id = 90001

    def __init__(self):
        self.chats = {
            "@welcome_group": SimpleNamespace(
                id=-100501, type="supergroup", title="Welcome Group", username="welcome_group"
            ),
            "@welcome_channel": SimpleNamespace(
                id=-100502, type="channel", title="Welcome Channel", username="welcome_channel"
            ),
        }
        self.bot_status = "administrator"
        self.forbidden = False
        self.sent = []

    async def get_chat(self, chat_ref):
        if chat_ref in self.chats:
            return self.chats[chat_ref]
        if chat_ref in {-100501, -100502}:
            return next(chat for chat in self.chats.values() if chat.id == chat_ref)
        raise Forbidden("chat not found")

    async def get_chat_member(self, chat_id, user_id):
        assert user_id == self.id
        return SimpleNamespace(status=self.bot_status)

    async def send_message(self, chat_id, text, parse_mode=None):
        if self.forbidden:
            raise Forbidden("user has not started the Bot")
        self.sent.append((chat_id, text, parse_mode))
        return SimpleNamespace(message_id=len(self.sent))


@pytest.fixture
def welcome_bot():
    return FakeWelcomeBot()


@pytest.fixture
def welcome_service(welcome_bot, records):
    return JoinWelcomeService(welcome_bot, records)


@pytest.mark.asyncio
async def test_adds_channel_and_group_only_when_bot_is_admin(welcome_service, welcome_bot):
    group, created = await welcome_service.add_target("@welcome_group", added_by=123)
    assert created is True
    assert group.data["chat_id"] == "-100501"
    assert group.data["chat_type"] == "supergroup"

    channel, created = await welcome_service.add_target("@welcome_channel", added_by=123)
    assert created is True
    assert channel.data["chat_id"] == "-100502"
    assert channel.data["chat_type"] == "channel"

    welcome_bot.bot_status = "member"
    with pytest.raises(JoinWelcomeError, match="administrator"):
        await welcome_service.add_target("@welcome_group")


@pytest.mark.asyncio
async def test_attached_chat_matches_by_numeric_id_and_removal_is_soft(welcome_service, records):
    await welcome_service.add_target("@welcome_group")
    chat = SimpleNamespace(id=-100501, type="supergroup", username="welcome_group")

    assert await welcome_service.is_target_chat(chat, []) is True
    removed = await welcome_service.remove_target("@welcome_group")
    assert removed is not None
    assert removed.status == "removed"
    assert await welcome_service.is_target_chat(chat, []) is False
    assert await records.get(removed.id) is not None


@pytest.mark.asyncio
async def test_force_join_reference_matches_group_username_and_channel_id(welcome_service):
    group = SimpleNamespace(id=-100701, type="supergroup", username="required_group")
    channel = SimpleNamespace(id=-100702, type="channel", username=None)

    assert await welcome_service.is_target_chat(group, ["@required_group"]) is True
    assert await welcome_service.is_target_chat(channel, ["-100702"]) is True
    assert await welcome_service.is_target_chat(group, ["-100799"]) is False


@pytest.mark.asyncio
async def test_one_welcome_per_member_per_chat(welcome_service, welcome_bot):
    user = SimpleNamespace(id=12345, first_name="Asha", is_bot=False)
    chat = welcome_bot.chats["@welcome_group"]

    assert await welcome_service.send_for_join(user, chat) is True
    assert await welcome_service.send_for_join(user, chat) is False
    assert len(welcome_bot.sent) == 1
    assert welcome_bot.sent[0][0] == user.id
    assert "Welcome Group" in welcome_bot.sent[0][1]

    records = await welcome_service.records.find("JOIN_WELCOME_DM", user_id=user.id)
    assert len(records) == 1
    assert records[0].status == "sent"


@pytest.mark.asyncio
async def test_forbidden_dm_is_queued_until_user_starts_the_bot(welcome_service, welcome_bot, records):
    user = SimpleNamespace(id=12346, first_name="New Member", is_bot=False)
    chat = welcome_bot.chats["@welcome_group"]
    welcome_bot.forbidden = True

    assert await welcome_service.send_for_join(user, chat) is False
    record = (await records.find("JOIN_WELCOME_DM", user_id=user.id))[0]
    assert record.status == "awaiting_start"
    assert welcome_bot.sent == []

    await records.save(
        "BOT_USER",
        {"user_id": user.id, "first_name": user.first_name, "broadcast_opt_out": False},
        status="active",
    )
    welcome_bot.forbidden = False

    assert await welcome_service.deliver_pending(user.id) == 1
    assert len(welcome_bot.sent) == 1
    refreshed = await records.get(record.id)
    assert refreshed.status == "sent"


@pytest.mark.asyncio
async def test_respects_user_opt_out_and_global_toggle(welcome_service, welcome_bot, records):
    user = SimpleNamespace(id=12347, first_name="Opted Out", is_bot=False)
    chat = welcome_bot.chats["@welcome_group"]
    await records.save(
        "BOT_USER",
        {"user_id": user.id, "first_name": user.first_name, "broadcast_opt_out": True},
        status="active",
    )

    assert await welcome_service.send_for_join(user, chat) is False
    record = (await records.find("JOIN_WELCOME_DM", user_id=user.id))[0]
    assert record.status == "opted_out"
    assert welcome_bot.sent == []

    await welcome_service.set_enabled(False)
    assert await welcome_service.send_for_join(
        SimpleNamespace(id=12348, first_name="Disabled", is_bot=False), chat
    ) is False



@pytest.mark.asyncio
async def test_chat_member_join_event_triggers_force_join_welcome_once(
    welcome_service, welcome_bot, monkeypatch
):
    from handlers import chat_tracking

    monkeypatch.setattr(
        chat_tracking,
        "CONFIG",
        SimpleNamespace(required_channel="@welcome_group"),
    )

    class FakeGiveawayService:
        async def list_active(self):
            return []

    user = SimpleNamespace(id=12349, first_name="Joiner", is_bot=False)
    chat = welcome_bot.chats["@welcome_group"]

    def make_update(old_status, new_status):
        event = SimpleNamespace(
            chat=chat,
            old_chat_member=SimpleNamespace(status=old_status),
            new_chat_member=SimpleNamespace(status=new_status, user=user),
        )
        return SimpleNamespace(chat_member=event)

    context = SimpleNamespace(
        bot_data={
            "join_welcome_service": welcome_service,
            "giveaway_service": FakeGiveawayService(),
        }
    )

    await chat_tracking.track_chat_member(make_update("left", "member"), context)
    await chat_tracking.track_chat_member(make_update("member", "administrator"), context)

    assert len(welcome_bot.sent) == 1
    record = (await welcome_service.records.find("JOIN_WELCOME_DM", user_id=user.id))[0]
    assert record.status == "sent"


@pytest.mark.asyncio
async def test_vote_destination_is_not_a_welcome_target_by_itself(
    welcome_service, welcome_bot, monkeypatch
):
    from handlers import chat_tracking

    monkeypatch.setattr(
        chat_tracking,
        "CONFIG",
        SimpleNamespace(required_channel="@different_force_join"),
    )

    class FakeGiveawayService:
        async def list_active(self):
            return [
                SimpleNamespace(data={
                    "required_channels": [],
                    "channel_id": -100501,
                })
            ]

    user = SimpleNamespace(id=12350, first_name="Voter", is_bot=False)
    event = SimpleNamespace(
        chat=welcome_bot.chats["@welcome_group"],
        old_chat_member=SimpleNamespace(status="left"),
        new_chat_member=SimpleNamespace(status="member", user=user),
    )
    context = SimpleNamespace(
        bot_data={
            "join_welcome_service": welcome_service,
            "giveaway_service": FakeGiveawayService(),
        }
    )

    await chat_tracking.track_chat_member(SimpleNamespace(chat_member=event), context)

    assert welcome_bot.sent == []
    assert await welcome_service.records.find("JOIN_WELCOME_DM", user_id=user.id) == []
