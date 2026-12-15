"""
tests/test_giveaway_host_gating.py

Only a host who has connected a channel they themselves administer can
create a giveaway there (mega-prompt follow-up: "the person who has added
the bot in channel can only host giveaway... the person who is not admin
in the channel cannot host... the bot can host in any channel, for that
it will ask the user to send the channel details").
"""
from __future__ import annotations
import asyncio
import pytest
from telegram.error import Forbidden, BadRequest
from services.giveaway_service import GiveawayService
from services.channel_service import ChannelService, ChannelError
from handlers import giveaway_wizard as wizard
from handlers import channel as channel_handlers
from security.callbacks import encode
from utils.keyboards import add_channel_keyboard

ALICE = 1001
BOT_ID = 999


class FakeChat:
    def __init__(self, id, type, title=None, username=None):
        self.id, self.type, self.title, self.username = id, type, title, username


class FakeMember:
    def __init__(self, status, can_post_messages=False, can_edit_messages=False):
        self.status = status
        self.can_post_messages = can_post_messages
        self.can_edit_messages = can_edit_messages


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
        key = (chat_id, user_id)
        if key in self.members:
            return self.members[key]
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
    def __init__(self):
        self.replies = []
        self.chat = type("Chat", (), {"type": "private"})()

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        self.replies.append((text, reply_markup))


class FakeUpdate:
    def __init__(self, user_id):
        self.message = FakeMessage()
        self.effective_user = FakeUser(user_id)
        self.callback_query = None


class FakeQuery:
    """Minimal callback-query stand-in. giveaway_wizard._reply() sends a
    NEW reply via query.message.reply_text (never edits in place), same
    as every other reply from this module."""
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
        self.message = None


class FakeContext:
    def __init__(self, bot_data, user_data, bot):
        self.bot_data, self.user_data, self.bot = bot_data, user_data, bot


class FakePremium:
    """Connecting/using your own channel(s) is now Premium-only — these
    tests exercise that path, so they run as a Premium host. See
    tests/test_giveaway_wizard.py for the free-host (default channel)
    path, which has no premium_service in bot_data at all."""
    async def is_active(self, user_id):
        return True


@pytest.fixture
def channel_bot():
    return FakeChannelBot()


@pytest.fixture
def giveaway_service(records, audit):
    return GiveawayService(records, audit)


@pytest.fixture
def channel_service(channel_bot, records, audit):
    return ChannelService(channel_bot, records, audit)


@pytest.mark.asyncio
async def test_host_with_no_connected_channel_is_asked_for_channel_details(giveaway_service, channel_service, channel_bot):
    bot_data = {"giveaway_service": giveaway_service, "channel_service": channel_service, "premium_service": FakePremium()}
    context = FakeContext(bot_data, {}, channel_bot)
    update = FakeUpdate(ALICE)

    await wizard.start_wizard(update, context)

    assert len(await giveaway_service.list_by_host(ALICE)) == 0
    assert context.user_data.get("awaiting_channel_input") is True
    text, markup = update.message.replies[0]
    assert "Send the channel's" in text


@pytest.mark.asyncio
async def test_host_with_one_channel_is_still_asked_to_confirm(giveaway_service, channel_service, channel_bot):
    """Even with exactly one connected channel, Create must pause and ask
    the host to confirm/pick it — never create instantly."""
    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    await channel_service.add_channel(ALICE, "@alice_channel")

    bot_data = {"giveaway_service": giveaway_service, "channel_service": channel_service, "premium_service": FakePremium()}
    context = FakeContext(bot_data, {}, channel_bot)
    update = FakeUpdate(ALICE)

    await wizard.start_wizard(update, context)

    assert len(await giveaway_service.list_by_host(ALICE)) == 0
    text, markup = update.message.replies[0]
    assert "Select which connected channel this giveaway should run in" in text

    channels = await channel_service.list_for_owner(ALICE)
    channel_record_id = channels[0].id
    channel_session = context.user_data["gw_channel_session"]

    # Tapping the channel continues into the campaign-details wizard;
    # no campaign is created until all required fields are supplied.
    cq_update = FakeCallbackUpdate(encode("gw_host_pick", channel_record_id, channel_session), ALICE)
    await wizard.host_channel_selected_callback(cq_update, context)

    assert len(await giveaway_service.list_by_host(ALICE)) == 0
    pending = context.user_data["gw_pending_create"]
    assert pending["step"] == "setup_mode"
    assert pending["channel_id"] == -100111
    assert pending["required_channels"] == [-100111]
    active = await channel_service.get_active_channel(ALICE)
    assert active is not None and active.data["chat_id"] == -100111


@pytest.mark.asyncio
async def test_host_with_multiple_channels_must_pick_before_creating(giveaway_service, channel_service, channel_bot):
    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    channel_bot.register_channel(-100222, "alice_second", ALICE)
    await channel_service.add_channel(ALICE, "@alice_channel")
    await channel_service.add_channel(ALICE, "@alice_second")

    bot_data = {"giveaway_service": giveaway_service, "channel_service": channel_service, "premium_service": FakePremium()}
    context = FakeContext(bot_data, {}, channel_bot)
    update = FakeUpdate(ALICE)

    await wizard.start_wizard(update, context)

    assert len(await giveaway_service.list_by_host(ALICE)) == 0
    text, markup = update.message.replies[0]
    assert "Select which connected channel this giveaway should run in" in text


@pytest.mark.asyncio
async def test_non_premium_host_picking_channel_continues_to_details_with_only_that_channel(giveaway_service, channel_service, channel_bot):
    """Non-Premium hosts never get a join-gate choice: required_channels
    is always just the one channel they picked to host in."""
    class NotPremium:
        async def is_active(self, user_id):
            return False

    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    channel_bot.register_channel(-100222, "alice_second", ALICE)
    await channel_service.add_channel(ALICE, "@alice_channel")
    await channel_service.add_channel(ALICE, "@alice_second")

    bot_data = {"giveaway_service": giveaway_service, "channel_service": channel_service, "premium_service": NotPremium()}
    context = FakeContext(bot_data, {
        "gw_channel_session": "nonpremium-session",
        "gw_channel_session_created_at": __import__("time").time(),
    }, channel_bot)
    channels = await channel_service.list_for_owner(ALICE)
    host_channel = next(c for c in channels if c.data["chat_id"] == -100111)

    cq_update = FakeCallbackUpdate(encode("gw_host_pick", host_channel.id, "nonpremium-session"), ALICE)
    await wizard.host_channel_selected_callback(cq_update, context)

    assert len(await giveaway_service.list_by_host(ALICE)) == 0
    pending = context.user_data["gw_pending_create"]
    assert pending["step"] == "setup_mode"
    assert pending["channel_id"] == -100111
    assert pending["required_channels"] == [-100111]


@pytest.mark.asyncio
async def test_premium_host_with_multiple_channels_is_asked_for_join_gate_channel(giveaway_service, channel_service, channel_bot):
    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    channel_bot.register_channel(-100222, "alice_second", ALICE)
    await channel_service.add_channel(ALICE, "@alice_channel")
    await channel_service.add_channel(ALICE, "@alice_second")

    bot_data = {"giveaway_service": giveaway_service, "channel_service": channel_service, "premium_service": FakePremium()}
    context = FakeContext(bot_data, {
        "gw_channel_session": "premium-session",
        "gw_channel_session_created_at": __import__("time").time(),
    }, channel_bot)
    channels = await channel_service.list_for_owner(ALICE)
    host_channel = next(c for c in channels if c.data["chat_id"] == -100111)
    other_channel = next(c for c in channels if c.data["chat_id"] == -100222)

    cq_update = FakeCallbackUpdate(encode("gw_host_pick", host_channel.id, "premium-session"), ALICE)
    await wizard.host_channel_selected_callback(cq_update, context)

    # Nothing created yet — a Premium host with more than one channel gets
    # one more tap: same join-gate channel, or a different one.
    assert len(await giveaway_service.list_by_host(ALICE)) == 0
    text, markup = cq_update.callback_query.message.replies[0]
    from utils.small_caps import sc
    assert sc("Join-Gate") in text
    assert context.user_data["gw_pending_host_channel_id"] == host_channel.id

    # Picking the OTHER channel as the join gate: hosted in one channel,
    # but participants must join the other one to enter.
    cq_update2 = FakeCallbackUpdate(encode("gw_join_pick", other_channel.id, "premium-session"), ALICE)
    await wizard.join_channel_selected_callback(cq_update2, context)

    assert len(await giveaway_service.list_by_host(ALICE)) == 0
    pending = context.user_data["gw_pending_create"]
    assert pending["step"] == "setup_mode"
    assert pending["channel_id"] == -100111
    assert pending["required_channels"] == [-100222]
    assert "gw_pending_host_channel_id" not in context.user_data


@pytest.mark.asyncio
async def test_premium_host_can_keep_same_join_gate_channel(giveaway_service, channel_service, channel_bot):
    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    channel_bot.register_channel(-100222, "alice_second", ALICE)
    await channel_service.add_channel(ALICE, "@alice_channel")
    await channel_service.add_channel(ALICE, "@alice_second")

    bot_data = {"giveaway_service": giveaway_service, "channel_service": channel_service, "premium_service": FakePremium()}
    context = FakeContext(bot_data, {
        "gw_channel_session": "same-join-session",
        "gw_channel_session_created_at": __import__("time").time(),
    }, channel_bot)
    channels = await channel_service.list_for_owner(ALICE)
    host_channel = next(c for c in channels if c.data["chat_id"] == -100111)

    cq_update = FakeCallbackUpdate(encode("gw_host_pick", host_channel.id, "same-join-session"), ALICE)
    await wizard.host_channel_selected_callback(cq_update, context)

    cq_update2 = FakeCallbackUpdate(encode("gw_join_same", "same-join-session"), ALICE)
    await wizard.join_channel_same_callback(cq_update2, context)

    assert len(await giveaway_service.list_by_host(ALICE)) == 0
    pending = context.user_data["gw_pending_create"]
    assert pending["step"] == "setup_mode"
    assert pending["channel_id"] == -100111
    assert pending["required_channels"] == [-100111]


@pytest.mark.asyncio
async def test_free_host_uses_default_channel_without_connecting_a_personal_channel(giveaway_service, channel_service, channel_bot):
    """Free hosts use the configured shared channel. Adding a personal
    hosting / Force Join channel is reserved for Premium users."""
    class NotPremium:
        async def is_active(self, user_id):
            return False

    bot_data = {"giveaway_service": giveaway_service, "channel_service": channel_service, "premium_service": NotPremium()}
    context = FakeContext(bot_data, {}, channel_bot)
    update = FakeUpdate(ALICE)

    await wizard.start_wizard(update, context)

    assert len(await giveaway_service.list_by_host(ALICE)) == 0
    assert context.user_data.get("awaiting_channel_input") is not True
    pending = context.user_data["gw_pending_create"]
    assert pending["step"] == "setup_mode"
    assert pending["channel_id"] == wizard._resolve_channel_id(giveaway_service)
    assert pending["required_channels"] == [wizard.CONFIG.required_channel]


@pytest.mark.asyncio
async def test_free_user_cannot_start_personal_channel_connection(channel_bot):
    class NotPremium:
        async def is_active(self, user_id):
            return False

    context = FakeContext({"premium_service": NotPremium()}, {}, channel_bot)
    update = FakeCallbackUpdate("channel_add", ALICE)

    await channel_handlers.add_channel_start_callback(update, context)

    assert update.callback_query.answers
    assert update.callback_query.answers[0][1] is True
    assert context.user_data.get("awaiting_channel_input") is not True


@pytest.mark.asyncio
async def test_free_user_cannot_bypass_premium_gate_with_pending_text(channel_service, channel_bot):
    class NotPremium:
        async def is_active(self, user_id):
            return False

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
async def test_non_admin_cannot_connect_someone_elses_channel_and_therefore_cannot_host(channel_service, channel_bot):
    NOT_ADMIN = 5555
    channel_bot.register_channel(-100111, "alice_channel", ALICE)  # only Alice is admin

    with pytest.raises(ChannelError) as exc:
        await channel_service.add_channel(NOT_ADMIN, "@alice_channel")
    assert exc.value.code == "requester_not_admin"



@pytest.mark.asyncio
async def test_premium_join_gate_back_returns_to_host_channel_picker(channel_service, channel_bot):
    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    channel_bot.register_channel(-100222, "alice_second", ALICE)
    await channel_service.add_channel(ALICE, "@alice_channel")
    await channel_service.add_channel(ALICE, "@alice_second")

    channels = await channel_service.list_for_owner(ALICE)
    host_channel = next(item for item in channels if item.data["chat_id"] == -100111)
    context = FakeContext(
        {"channel_service": channel_service},
        {
            "gw_pending_host_channel_id": host_channel.id,
            "gw_channel_session": "join-back-session",
            "gw_channel_session_created_at": __import__("time").time(),
        },
        channel_bot,
    )
    update = FakeCallbackUpdate(encode("gw_back_join", "join-back-session"), ALICE)

    await wizard.giveaway_back_join_channel_callback(update, context)

    assert context.user_data["gw_pending_host_channel_id"] == host_channel.id
    text, markup = update.callback_query.message.replies[-1]
    callbacks = [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
    ]
    assert any(item.startswith(f"gw_host_pick:{host_channel.id}:") for item in callbacks)
    assert "Select which connected channel this giveaway should run in" in text


@pytest.mark.asyncio
async def test_setup_mode_back_returns_to_verified_channel_picker(giveaway_service, channel_service, channel_bot):
    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    await channel_service.add_channel(ALICE, "@alice_channel")

    bot_data = {
        "giveaway_service": giveaway_service,
        "channel_service": channel_service,
        "premium_service": FakePremium(),
    }
    context = FakeContext(bot_data, {
        "gw_channel_session": "setup-back-session",
        "gw_channel_session_created_at": __import__("time").time(),
    }, channel_bot)
    channel_record = (await channel_service.list_for_owner(ALICE))[0]
    update = FakeCallbackUpdate(encode("gw_host_pick", channel_record.id, "setup-back-session"), ALICE)
    await wizard.host_channel_selected_callback(update, context)

    pending = context.user_data["gw_pending_create"]
    token = pending["creation_key"]
    back = FakeCallbackUpdate(encode("gw_back", "setup_mode", token), ALICE)
    await wizard.giveaway_back_callback(back, context)

    assert "gw_pending_create" not in context.user_data
    text, markup = back.callback_query.message.replies[-1]
    callbacks = [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
    ]
    assert any(item.startswith(f"gw_host_pick:{channel_record.id}:") for item in callbacks)
    assert "Select which connected channel this giveaway should run in" in text



@pytest.mark.asyncio
async def test_old_channel_picker_button_cannot_select_channel_in_new_setup_session(
    giveaway_service, channel_service, channel_bot
):
    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    await channel_service.add_channel(ALICE, "@alice_channel")
    bot_data = {
        "giveaway_service": giveaway_service,
        "channel_service": channel_service,
        "premium_service": FakePremium(),
    }
    context = FakeContext(bot_data, {}, channel_bot)

    await wizard.start_wizard(FakeUpdate(ALICE), context)
    old_session = context.user_data["gw_channel_session"]
    await wizard.start_wizard(FakeUpdate(ALICE), context)
    current_session = context.user_data["gw_channel_session"]
    assert current_session != old_session

    channel = (await channel_service.list_for_owner(ALICE))[0]
    stale = FakeCallbackUpdate(encode("gw_host_pick", channel.id, old_session), ALICE)
    await wizard.host_channel_selected_callback(stale, context)

    assert "gw_pending_create" not in context.user_data
    assert context.user_data["gw_channel_session"] == current_session
    assert any(alert for _, alert in stale.callback_query.answers)
    assert await giveaway_service.list_by_host(ALICE) == []


@pytest.mark.asyncio
async def test_old_join_gate_back_button_cannot_replace_current_channel_picker(
    channel_service, channel_bot
):
    channel_bot.register_channel(-100111, "alice_channel", ALICE)
    await channel_service.add_channel(ALICE, "@alice_channel")
    channels = await channel_service.list_for_owner(ALICE)
    host_channel = channels[0]
    context = FakeContext(
        {"channel_service": channel_service},
        {
            "gw_pending_host_channel_id": host_channel.id,
            "gw_channel_session": "current-channel-session",
            "gw_channel_session_created_at": __import__("time").time(),
        },
        channel_bot,
    )
    stale = FakeCallbackUpdate(encode("gw_back_join", "previous-channel-session"), ALICE)

    await wizard.giveaway_back_join_channel_callback(stale, context)

    assert context.user_data["gw_channel_session"] == "current-channel-session"
    assert any(alert for _, alert in stale.callback_query.answers)
    assert stale.callback_query.message.replies == []
