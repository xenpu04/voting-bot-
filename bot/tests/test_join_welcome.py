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
        self.can_send_welcome_messages = True
        self.can_invite_users = True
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
        return SimpleNamespace(
            status=self.bot_status,
            can_send_welcome_messages=self.can_send_welcome_messages,
            can_invite_users=self.can_invite_users,
        )

    async def send_message(self, chat_id, text, parse_mode=None, api_kwargs=None):
        if self.forbidden:
            raise Forbidden("Telegram rejected the test send")
        item = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "api_kwargs": api_kwargs or {},
        }
        self.sent.append(item)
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

    welcome_bot.can_send_welcome_messages = False
    with pytest.raises(JoinWelcomeError, match="Send Welcome Messages"):
        await welcome_service.add_target("@welcome_group")

    welcome_bot.can_send_welcome_messages = True
    welcome_bot.can_invite_users = False
    with pytest.raises(JoinWelcomeError, match="Invite Users"):
        await welcome_service.add_target("@welcome_channel")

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
async def test_one_private_group_welcome_per_join_event_without_start(welcome_service, welcome_bot):
    user = SimpleNamespace(id=12345, first_name="Asha", is_bot=False)
    chat = welcome_bot.chats["@welcome_group"]

    assert await welcome_service.send_for_join(user, chat, event_id="update-1") is True
    assert await welcome_service.send_for_join(user, chat, event_id="update-1") is False
    assert len(welcome_bot.sent) == 1

    sent = welcome_bot.sent[0]
    assert sent["chat_id"] == chat.id
    assert sent["api_kwargs"]["ephemeral_message_parameters"] == {
        "receiver_user_id": user.id
    }
    assert "Welcome Group" in sent["text"]

    # No BOT_USER/private /start record is needed for an ephemeral group welcome.
    assert await welcome_service.records.find("BOT_USER", user_id=user.id) == []
    records = await welcome_service.records.find("JOIN_WELCOME_DM", user_id=user.id)
    assert len(records) == 1
    assert records[0].status == "sent"
    assert records[0].data["delivery_mode"] == "ephemeral_group_welcome"


@pytest.mark.asyncio
async def test_rejoining_after_leaving_gets_a_new_welcome(welcome_service, welcome_bot):
    user = SimpleNamespace(id=123451, first_name="Rejoiner", is_bot=False)
    chat = welcome_bot.chats["@welcome_group"]

    assert await welcome_service.send_for_join(user, chat, event_id="update-101") is True
    assert await welcome_service.send_for_join(user, chat, event_id="update-202") is True
    assert len(welcome_bot.sent) == 2
    records = await welcome_service.records.find("JOIN_WELCOME_DM", user_id=user.id)
    assert len(records) == 2


@pytest.mark.asyncio
async def test_join_request_sends_real_private_dm_without_start_and_deduplicates(
    welcome_service, welcome_bot
):
    user = SimpleNamespace(id=12346, first_name="Requesting User", is_bot=False)
    chat = welcome_bot.chats["@welcome_channel"]
    temporary_private_chat_id = 1234567890123

    assert await welcome_service.send_for_join_request(
        user, chat, temporary_private_chat_id, event_id="request-update-1"
    ) is True
    # The later accepted membership update for the same join event must not send twice.
    assert await welcome_service.send_for_join(
        user, chat, event_id="request-update-1"
    ) is False

    assert len(welcome_bot.sent) == 1
    sent = welcome_bot.sent[0]
    assert sent["chat_id"] == temporary_private_chat_id
    assert sent["api_kwargs"] == {}
    assert "request to join" in sent["text"]
    records = await welcome_service.records.find("JOIN_WELCOME_DM", user_id=user.id)
    assert len(records) == 1
    assert records[0].status == "sent"


@pytest.mark.asyncio
async def test_normal_channel_subscription_cannot_use_ephemeral_group_welcome(
    welcome_service, welcome_bot
):
    user = SimpleNamespace(id=12347, first_name="Channel Member", is_bot=False)
    chat = welcome_bot.chats["@welcome_channel"]
    assert await welcome_service.send_for_join(user, chat, event_id="channel-join-1") is False
    assert welcome_bot.sent == []


@pytest.mark.asyncio
async def test_respects_user_opt_out_and_global_toggle(welcome_service, welcome_bot, records):
    user = SimpleNamespace(id=12348, first_name="Opted Out", is_bot=False)
    chat = welcome_bot.chats["@welcome_group"]
    await records.save(
        "BOT_USER",
        {"user_id": user.id, "first_name": user.first_name, "broadcast_opt_out": True},
        status="active",
    )

    assert await welcome_service.send_for_join(user, chat, event_id="opt-out-1") is False
    record = (await records.find("JOIN_WELCOME_DM", user_id=user.id))[0]
    assert record.status == "opted_out"
    assert welcome_bot.sent == []

    await welcome_service.set_enabled(False)
    assert await welcome_service.send_for_join(
        SimpleNamespace(id=12349, first_name="Disabled", is_bot=False),
        chat,
        event_id="disabled-1",
    ) is False
    assert welcome_bot.sent == []


@pytest.mark.asyncio
async def test_legacy_pending_welcome_can_be_delivered_after_private_start(
    welcome_service, welcome_bot, records
):
    user_id = 12350
    record = await records.save(
        "JOIN_WELCOME_DM",
        {
            "chat_id": "-100501",
            "chat_title": "Welcome Group",
            "user_id": user_id,
            "first_name": "Legacy User",
            "delivery_mode": "legacy_private_dm",
        },
        status="awaiting_start",
    )
    await records.save(
        "BOT_USER",
        {"user_id": user_id, "first_name": "Legacy User", "broadcast_opt_out": False},
        status="active",
    )

    assert await welcome_service.deliver_pending(user_id) == 1
    assert welcome_bot.sent[0]["chat_id"] == user_id
    assert welcome_bot.sent[0]["api_kwargs"] == {}
    assert (await records.get(record.id)).status == "sent"


@pytest.mark.asyncio
async def test_chat_member_join_event_triggers_private_welcome_once(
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

    user = SimpleNamespace(id=12351, first_name="Joiner", is_bot=False)
    chat = welcome_bot.chats["@welcome_group"]

    def make_update(old_status, new_status, update_id):
        event = SimpleNamespace(
            chat=chat,
            old_chat_member=SimpleNamespace(status=old_status),
            new_chat_member=SimpleNamespace(status=new_status, user=user),
        )
        return SimpleNamespace(chat_member=event, update_id=update_id)

    context = SimpleNamespace(
        bot_data={
            "join_welcome_service": welcome_service,
            "giveaway_service": FakeGiveawayService(),
        }
    )

    await chat_tracking.track_chat_member(make_update("left", "member", 8001), context)
    await chat_tracking.track_chat_member(make_update("left", "member", 8001), context)
    assert len(welcome_bot.sent) == 1
    record = (await welcome_service.records.find("JOIN_WELCOME_DM", user_id=user.id))[0]
    assert record.status == "sent"

@pytest.mark.asyncio
async def test_chat_join_request_handler_uses_temporary_private_chat_id(
    welcome_service, welcome_bot, monkeypatch
):
    from handlers import chat_tracking

    monkeypatch.setattr(
        chat_tracking,
        "CONFIG",
        SimpleNamespace(required_channel="@welcome_channel"),
    )

    class FakeGiveawayService:
        async def list_active(self):
            return []

    user = SimpleNamespace(id=12352, first_name="Request Member", is_bot=False)
    event = SimpleNamespace(
        chat=welcome_bot.chats["@welcome_channel"],
        from_user=user,
        user_chat_id=1234567890123,
    )
    update = SimpleNamespace(chat_join_request=event, update_id=9001)
    context = SimpleNamespace(bot_data={
        "join_welcome_service": welcome_service,
        "giveaway_service": FakeGiveawayService(),
    })

    await chat_tracking.track_chat_join_request(update, context)

    assert len(welcome_bot.sent) == 1
    assert welcome_bot.sent[0]["chat_id"] == event.user_chat_id
    assert welcome_bot.sent[0]["api_kwargs"] == {}
    assert "request to join" in welcome_bot.sent[0]["text"]
    assert await welcome_service.records.find("BOT_USER", user_id=user.id) == []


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
