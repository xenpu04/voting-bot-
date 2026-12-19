"""
Giveaway destination channels are independent from the Premium Force Join
channel settings. Every host explicitly chooses a publication destination;
only Force Join continues to use the existing CHANNEL records.
"""
from __future__ import annotations

import asyncio
import time

import pytest
from telegram.error import Forbidden, BadRequest

from config import CONFIG
from services.giveaway_service import GiveawayService
from services.channel_service import ChannelService, ChannelError
from services.giveaway_host_channel_service import GiveawayHostChannelService
from handlers import giveaway_wizard as wizard
from handlers import channel as channel_handlers
from security.callbacks import encode


ALICE = 1001
BOT_ID = 999


class FakeChat:
    def __init__(self, id, type, title=None, username=None):
        self.id, self.type, self.title, self.username = id, type, title, username


class FakeMember:
    def __init__(
        self, status, can_post_messages=False, can_edit_messages=False,
        can_delete_messages=True,
    ):
        self.status = status
        self.can_post_messages = can_post_messages
        self.can_edit_messages = can_edit_messages
        self.can_delete_messages = can_delete_messages


class FakeChannelBot:
    def __init__(self):
        self.id = BOT_ID
        self.username = "TestVoteBot"
        self.chats = {}
        self.members = {}

    def register_channel(self, chat_id, username, owner_id):
        self.chats[chat_id] = FakeChat(chat_id, "channel", f"Channel {chat_id}", username)
        self.members[(chat_id, BOT_ID)] = FakeMember("administrator", True, True)
        self.members[(chat_id, owner_id)] = FakeMember("creator")

    async def get_chat(self, chat_id):
        if isinstance(chat_id, str) and chat_id.startswith("@"):
            for c in self.chats.values():
                if c.username == chat_id[1:]:
                    return c
            raise BadRequest("not found")
        if chat_id in self.chats:
            return self.chats[chat_id]
        raise BadRequest("not found")

    async def get_chat_member(self, chat_id, user_id):
        member = self.members.get((chat_id, user_id))
        if member is not None:
            return member
        raise Forbidden("absent")

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        await asyncio.sleep(0)
        class Msg:
            pass
        m = Msg()
        m.message_id = 1
        return m


class FakeUser:
    def __init__(self, id_):
        self.id, self.first_name, self.username = id_, "Alice", None


class FakeMessage:
    def __init__(self, text=""):
        self.replies = []
        self.text = text
        self.chat = type("Chat", (), {"type": "private"})()

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        self.replies.append((text, reply_markup))


class FakeUpdate:
    def __init__(self, user_id):
        self.message = FakeMessage()
        self.effective_message = self.message
        self.effective_user = FakeUser(user_id)
        self.effective_chat = type("Chat", (), {"type": "private"})()
        self.callback_query = None


class FakeQuery:
    def __init__(self, data, user_id):
        self.data = data
        self.message = FakeMessage()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


class FakeCallbackUpdate:
    def __init__(self, data, user_id):
        self.callback_query = FakeQuery(data, user_id)
        self.effective_user = FakeUser(user_id)
        self.effective_chat = type("Chat", (), {"type": "private"})()
        self.effective_message = self.callback_query.message
        self.message = None


class FakeContext:
    def __init__(self, bot_data, user_data, bot):
        self.bot_data, self.user_data, self.bot = bot_data, user_data, bot


class FakePremium:
    async def is_active(self, user_id):
        return True


class NotPremium:
    async def is_active(self, user_id):
        return False


@pytest.fixture
def channel_bot():
    return FakeChannelBot()


@pytest.fixture
def giveaway_service(records, audit):
    return GiveawayService(records, audit)


@pytest.fixture
def channel_service(channel_bot, records, audit):
    """Existing CHANNEL records remain Force Join settings only."""
    return ChannelService(channel_bot, records, audit)


@pytest.fixture
def giveaway_host_channel_service(channel_bot, records, audit):
    return GiveawayHostChannelService(channel_bot, records, audit)


def _buttons(markup):
    return [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
        if button.callback_data
    ]


@pytest.mark.asyncio
async def test_host_without_a_destination_is_prompted_to_add_a_link(giveaway_service, giveaway_host_channel_service, channel_bot):
    context = FakeContext(
        {"giveaway_service": giveaway_service, "giveaway_host_channel_service": giveaway_host_channel_service},
        {},
        channel_bot,
    )
    update = FakeUpdate(ALICE)

    await wizard.start_wizard(update, context)

    assert await giveaway_service.list_by_host(ALICE) == []
    text, markup = update.message.replies[0]
    assert "Connect the channel where you want to publish this giveaway" in text
    assert any(item.startswith("gw_host_add:") for item in _buttons(markup))
    assert "awaiting_giveaway_host_channel_input" not in context.user_data


@pytest.mark.asyncio
async def test_host_with_one_destination_must_select_it_and_force_join_stays_default(
    giveaway_service, giveaway_host_channel_service, channel_bot
):
    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    await giveaway_host_channel_service.add_channel(ALICE, "@alice_channel")

    context = FakeContext(
        {"giveaway_service": giveaway_service, "giveaway_host_channel_service": giveaway_host_channel_service},
        {},
        channel_bot,
    )
    update = FakeUpdate(ALICE)
    await wizard.start_wizard(update, context)

    assert await giveaway_service.list_by_host(ALICE) == []
    text, _ = update.message.replies[0]
    assert "Choose the channel where this giveaway will be published" in text

    host_channel = (await giveaway_host_channel_service.list_for_owner(ALICE))[0]
    token = context.user_data["gw_channel_session"]
    choice = FakeCallbackUpdate(encode("gw_host_pick", host_channel.id, token), ALICE)
    await wizard.host_channel_selected_callback(choice, context)

    pending = context.user_data["gw_pending_create"]
    assert pending["step"] == "setup_mode"
    assert pending["channel_id"] == -100111
    assert pending["hosting_channel_record_id"] == host_channel.id
    assert pending["required_channels"] == [CONFIG.required_channel]
    assert pending["channel_id"] not in pending["required_channels"]
    assert "gw_pending_create" in context.user_data


@pytest.mark.asyncio
async def test_free_host_also_must_choose_a_giveaway_destination(
    giveaway_service, giveaway_host_channel_service, channel_bot
):
    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    await giveaway_host_channel_service.add_channel(ALICE, "@alice_channel")
    context = FakeContext(
        {
            "giveaway_service": giveaway_service,
            "giveaway_host_channel_service": giveaway_host_channel_service,
            "premium_service": NotPremium(),
        },
        {},
        channel_bot,
    )
    update = FakeUpdate(ALICE)

    await wizard.start_wizard(update, context)

    assert "gw_pending_create" not in context.user_data
    assert "gw_channel_session" in context.user_data
    assert "Choose the channel where this giveaway will be published" in update.message.replies[0][0]


@pytest.mark.asyncio
async def test_force_join_channel_record_cannot_be_selected_as_hosting_destination(
    giveaway_service, giveaway_host_channel_service, channel_service, channel_bot
):
    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    force_join = await channel_service.add_channel(ALICE, "@alice_channel")
    context = FakeContext(
        {
            "giveaway_service": giveaway_service,
            "giveaway_host_channel_service": giveaway_host_channel_service,
            "channel_service": channel_service,
        },
        {"gw_channel_session": "separate-session", "gw_channel_session_created_at": time.time()},
        channel_bot,
    )
    stale_or_wrong_type = FakeCallbackUpdate(
        encode("gw_host_pick", force_join.id, "separate-session"), ALICE
    )

    await wizard.host_channel_selected_callback(stale_or_wrong_type, context)

    assert "gw_pending_create" not in context.user_data
    assert stale_or_wrong_type.callback_query.answers
    # The callback is answered and access is denied in the reply message;
    # this branch deliberately does not require a modal alert.
    assert stale_or_wrong_type.callback_query.message.replies


@pytest.mark.asyncio
async def test_premium_host_can_choose_a_distinct_force_join_channel(
    giveaway_service, giveaway_host_channel_service, channel_service, channel_bot
):
    channel_bot.register_channel(-100111, "hosting_channel", ALICE)
    channel_bot.register_channel(-100222, "force_join_channel", ALICE)
    host_rec = await giveaway_host_channel_service.add_channel(ALICE, "@hosting_channel")
    join_rec = await channel_service.add_channel(ALICE, "@force_join_channel")

    context = FakeContext(
        {
            "giveaway_service": giveaway_service,
            "giveaway_host_channel_service": giveaway_host_channel_service,
            "channel_service": channel_service,
            "premium_service": FakePremium(),
        },
        {"gw_channel_session": "premium-session", "gw_channel_session_created_at": time.time()},
        channel_bot,
    )
    pick_host = FakeCallbackUpdate(encode("gw_host_pick", host_rec.id, "premium-session"), ALICE)
    await wizard.host_channel_selected_callback(pick_host, context)

    assert "gw_pending_create" not in context.user_data
    assert context.user_data["gw_pending_host_channel_id"] == host_rec.id
    join_pick = FakeCallbackUpdate(encode("gw_join_pick", join_rec.id, "premium-session"), ALICE)
    await wizard.join_channel_selected_callback(join_pick, context)

    pending = context.user_data["gw_pending_create"]
    assert pending["channel_id"] == -100111
    assert pending["hosting_channel_record_id"] == host_rec.id
    assert pending["required_channels"] == [-100222]


@pytest.mark.asyncio
async def test_premium_host_can_keep_default_force_join_separate_from_host_channel(
    giveaway_service, giveaway_host_channel_service, channel_service, channel_bot
):
    channel_bot.register_channel(-100111, "hosting_channel", ALICE)
    channel_bot.register_channel(-100222, "another_force_join", ALICE)
    host_rec = await giveaway_host_channel_service.add_channel(ALICE, "@hosting_channel")
    await channel_service.add_channel(ALICE, "@another_force_join")

    context = FakeContext(
        {
            "giveaway_service": giveaway_service,
            "giveaway_host_channel_service": giveaway_host_channel_service,
            "channel_service": channel_service,
            "premium_service": FakePremium(),
        },
        {"gw_channel_session": "join123456", "gw_channel_session_created_at": time.time()},
        channel_bot,
    )
    pick_host = FakeCallbackUpdate(encode("gw_host_pick", host_rec.id, "join123456"), ALICE)
    await wizard.host_channel_selected_callback(pick_host, context)
    choose_default = FakeCallbackUpdate(encode("gw_join_default", "join123456"), ALICE)
    await wizard.join_channel_same_callback(choose_default, context)

    pending = context.user_data["gw_pending_create"]
    assert pending["channel_id"] == -100111
    assert pending["required_channels"] == [CONFIG.required_channel]
    assert pending["required_channels"] != [pending["channel_id"]]


@pytest.mark.asyncio
async def test_back_from_force_join_returns_to_host_picker_without_crossing_record_types(
    giveaway_service, giveaway_host_channel_service, channel_service, channel_bot
):
    channel_bot.register_channel(-100111, "hosting_channel", ALICE)
    channel_bot.register_channel(-100222, "force_join_channel", ALICE)
    host_rec = await giveaway_host_channel_service.add_channel(ALICE, "@hosting_channel")
    await channel_service.add_channel(ALICE, "@force_join_channel")

    context = FakeContext(
        {
            "giveaway_service": giveaway_service,
            "giveaway_host_channel_service": giveaway_host_channel_service,
            "channel_service": channel_service,
            "premium_service": FakePremium(),
        },
        {
            "gw_pending_host_channel_id": host_rec.id,
            "gw_channel_session": "back-session",
            "gw_channel_session_created_at": time.time(),
        },
        channel_bot,
    )
    back = FakeCallbackUpdate(encode("gw_back_join", "back-session"), ALICE)
    await wizard.giveaway_back_join_channel_callback(back, context)

    assert context.user_data["gw_pending_host_channel_id"] == host_rec.id
    text, markup = back.callback_query.message.replies[-1]
    assert any(item.startswith(f"gw_host_pick:{host_rec.id}:") for item in _buttons(markup))
    assert "Choose the channel where this giveaway will be published" in text


@pytest.mark.asyncio
async def test_back_from_setup_returns_to_separate_hosting_picker(
    giveaway_service, giveaway_host_channel_service, channel_bot
):
    channel_bot.register_channel(-100111, "hosting_channel", ALICE)
    host_rec = await giveaway_host_channel_service.add_channel(ALICE, "@hosting_channel")
    context = FakeContext(
        {
            "giveaway_service": giveaway_service,
            "giveaway_host_channel_service": giveaway_host_channel_service,
        },
        {"gw_channel_session": "setup-back", "gw_channel_session_created_at": time.time()},
        channel_bot,
    )
    selected = FakeCallbackUpdate(encode("gw_host_pick", host_rec.id, "setup-back"), ALICE)
    await wizard.host_channel_selected_callback(selected, context)
    token = context.user_data["gw_pending_create"]["creation_key"]

    back = FakeCallbackUpdate(encode("gw_back", "setup_mode", token), ALICE)
    await wizard.giveaway_back_callback(back, context)

    assert "gw_pending_create" not in context.user_data
    text, markup = back.callback_query.message.replies[-1]
    assert any(item.startswith(f"gw_host_pick:{host_rec.id}:") for item in _buttons(markup))
    assert "Choose the channel where this giveaway will be published" in text


@pytest.mark.asyncio
async def test_stale_picker_callback_cannot_use_old_force_join_record_as_host_channel(
    giveaway_service, giveaway_host_channel_service, channel_service, channel_bot
):
    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    force_join = await channel_service.add_channel(ALICE, "@alice_channel")
    context = FakeContext(
        {
            "giveaway_service": giveaway_service,
            "giveaway_host_channel_service": giveaway_host_channel_service,
            "channel_service": channel_service,
        },
        {"gw_channel_session": "current-session", "gw_channel_session_created_at": time.time()},
        channel_bot,
    )
    old = FakeCallbackUpdate(encode("gw_host_pick", force_join.id, "old-session"), ALICE)

    await wizard.host_channel_selected_callback(old, context)

    assert "gw_pending_create" not in context.user_data
    assert context.user_data["gw_channel_session"] == "current-session"
    assert any(alert for _, alert in old.callback_query.answers)
    assert await giveaway_service.list_by_host(ALICE) == []


@pytest.mark.asyncio
async def test_free_user_cannot_start_force_join_channel_connection(channel_bot):
    context = FakeContext({"premium_service": NotPremium()}, {}, channel_bot)
    update = FakeCallbackUpdate("channel_add", ALICE)

    await channel_handlers.add_channel_start_callback(update, context)

    assert update.callback_query.answers
    assert update.callback_query.answers[0][1] is True
    assert context.user_data.get("awaiting_channel_input") is not True


@pytest.mark.asyncio
async def test_free_user_cannot_bypass_force_join_premium_gate_with_pending_text(channel_service, channel_bot):
    context = FakeContext(
        {"premium_service": NotPremium(), "channel_service": channel_service},
        {"awaiting_channel_input": True},
        channel_bot,
    )
    update = FakeUpdate(ALICE)

    handled = await channel_handlers.handle_channel_input_text(update, context)

    assert handled is True
    assert context.user_data.get("awaiting_channel_input") is not True
    assert update.message.replies
    assert "Premium" in update.message.replies[0][0]


@pytest.mark.asyncio
async def test_non_admin_cannot_connect_someone_elses_force_join_channel(channel_service, channel_bot):
    not_admin = 5555
    channel_bot.register_channel(-100111, "alice_channel", ALICE)

    with pytest.raises(ChannelError) as exc:
        await channel_service.add_channel(not_admin, "@alice_channel")
    assert exc.value.code == "requester_not_admin"
