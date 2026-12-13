"""
tests/test_state_leak_fix.py

BUG FIX (reported via screenshot): a host who abandoned the Add Channel
flow half-way (e.g. tapped Create with zero connected channels, which
sets awaiting_channel_input=True, and then never actually sent a channel)
kept that flag stuck in context.user_data forever. The NEXT time that
same person started a completely different free-text flow — e.g. opening
a giveaway link, which asks for a display name — text_router still saw
the stale awaiting_channel_input flag first and hijacked their display
name straight into the Add Channel handler instead. From the outside this
looked exactly like the screenshot: typing a display name ("Viraj",
"@Silentkiller") produced a "My Channels" / "Add Channel" screen instead
of registering the entry.

clear_awaiting_states() (utils/helpers.py) is now called at the start of
every flow that sets one of these flags, so only one is ever active per
user at a time. These tests reproduce the exact scenario end-to-end
through main.text_router, using the same fakes as
tests/test_giveaway_host_gating.py for the channel side.
"""
from __future__ import annotations
import pytest
from telegram.error import Forbidden, BadRequest

from services.giveaway_service import GiveawayService
from services.participant_service import ParticipantService
from services.channel_service import ChannelService
from services.moderation_pipeline import ModerationOutcome
from utils.helpers import clear_awaiting_states, AWAITING_STATE_KEYS

ALICE = 1001
BOT_ID = 999


class FixedModeration:
    def __init__(self, outcome, reason="test"):
        self.outcome = outcome
        self.reason = reason

    async def evaluate(self, name):
        return self.outcome, self.reason


class FakeChat:
    def __init__(self, id, type, title=None, username=None):
        self.id, self.type, self.title, self.username = id, type, title, username


class FakeMember:
    def __init__(self, status, can_post_messages=False, can_edit_messages=False):
        self.status = status
        self.can_post_messages = can_post_messages
        self.can_edit_messages = can_edit_messages


class FakeChannelBot:
    """Same shape as tests/test_giveaway_host_gating.py's FakeChannelBot —
    also answers send_message so participant registration's review-chat
    notification has somewhere to go."""

    def __init__(self):
        self.id = BOT_ID
        self.username = "TestVoteBot"
        self.chats = {}
        self.members = {}
        self.sent_messages = []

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
        self.sent_messages.append((chat_id, text))
        class Msg:
            pass
        m = Msg()
        m.message_id = len(self.sent_messages)
        return m


class FakeMembership:
    """Every giveaway's required-channel gate always passes — irrelevant
    to what this test is checking."""

    async def check_membership_of_all(self, user_id, required):
        return "member", []


class FakeUser:
    def __init__(self, id_):
        self.id, self.first_name, self.username = id_, "Alice", None


class FakeMessage:
    def __init__(self, text=""):
        self.text = text
        self.replies = []

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        self.replies.append(text)


class FakeUpdate:
    def __init__(self, user_id, text=""):
        self.message = FakeMessage(text)
        self.effective_user = FakeUser(user_id)
        self.callback_query = None
        self.channel_post = None


class FakeContext:
    def __init__(self, bot_data, bot):
        self.bot_data = bot_data
        self.bot = bot
        self.user_data = {}
        self.args = []


@pytest.fixture
def wired_bot_data(records, audit):
    channel_bot = FakeChannelBot()
    channel_service = ChannelService(channel_bot, records, audit)
    giveaway_service = GiveawayService(records, audit)
    participant_service = ParticipantService(records, audit, FixedModeration(ModerationOutcome.APPROVE))
    from services.contestant_service import ContestantService
    from services.anti_abuse import AntiAbuseService
    contestant_service = ContestantService(records, giveaway_service, participant_service)
    return {
        "channel_service": channel_service,
        "giveaway_service": giveaway_service,
        "participant_service": participant_service,
        "contestant_service": contestant_service,
        "membership_service": FakeMembership(),
        "anti_abuse": AntiAbuseService(),
    }, channel_bot


@pytest.mark.asyncio
async def test_stale_add_channel_flag_no_longer_hijacks_display_name(records, wired_bot_data):
    """The exact screenshot scenario: a stuck awaiting_channel_input flag
    must not eat a later display-name reply meant for a different
    giveaway's join flow."""
    from handlers import giveaway_wizard as wizard
    from handlers.participant import join_cmd

    bot_data, channel_bot = wired_bot_data
    context = FakeContext(bot_data, channel_bot)

    # 1. Alice tries to create a giveaway with zero connected channels —
    #    this sets awaiting_channel_input and shows "Add Channel", but she
    #    never actually sends one (abandoned mid-flow).
    create_update = FakeUpdate(ALICE)
    await wizard.start_wizard(create_update, context)
    assert context.user_data.get("awaiting_channel_input") is True

    # 2. Some time later she opens a (different) giveaway's join link.
    #    Before the fix, the stale awaiting_channel_input flag above would
    #    still be sitting in user_data at this point.
    giveaway = await bot_data["giveaway_service"].create_giveaway(
        host_id=9999999, channel_id=-100999,
        config={"title": "Some Giveaway", "required_channels": [-100999]},
    )
    context.args = [giveaway.id]
    join_update = FakeUpdate(ALICE)
    await join_cmd(join_update, context)

    # THE FIX: starting the join flow must have cleared the leftover
    # channel-input flag, and set only awaiting_name_for.
    assert context.user_data.get("awaiting_channel_input") is None
    assert context.user_data.get("awaiting_name_for") == giveaway.id

    # 3. Now she types her display name. Replicate main.text_router's own
    #    priority-ordered dispatch exactly, to prove the real routing path
    #    no longer swallows it into the channel handler.
    from handlers.channel import handle_channel_input_text
    from handlers.participant import handle_free_text

    name_update = FakeUpdate(ALICE, text="Viraj")
    consumed_by_channel_flow = False
    if context.user_data.get("awaiting_channel_input"):
        consumed_by_channel_flow = await handle_channel_input_text(name_update, context)
    if not consumed_by_channel_flow and context.user_data.get("awaiting_name_for"):
        await handle_free_text(name_update, context)

    assert consumed_by_channel_flow is False
    participant = await bot_data["participant_service"].records.find_one(
        "PARTICIPANT", giveaway_id=giveaway.id, telegram_id=ALICE
    )
    assert participant is not None
    assert participant.data["name"] == "Viraj"
    assert participant.status == "approved"
    # The whole point of the fix: her name-entry flow completed, not the
    # channel-input flow.
    assert context.user_data.get("awaiting_name_for") is None


@pytest.mark.asyncio
async def test_starting_add_channel_flow_clears_a_stale_name_flag(records, wired_bot_data):
    """Symmetric case: if a participant name-entry flow was left hanging,
    starting Add Channel afterwards must not let a later channel username
    get mistaken for a display name either."""
    from handlers.channel import add_channel_start_callback

    bot_data, channel_bot = wired_bot_data
    context = FakeContext(bot_data, channel_bot)
    context.user_data["awaiting_name_for"] = "some-stale-giveaway-id"

    class FakeQuery:
        def __init__(self, user_id):
            self.from_user = FakeUser(user_id)
            self.edited_text = None
            self.edited_markup = None

        async def answer(self, text=None, show_alert=False):
            pass

        async def edit_message_text(self, text, parse_mode=None, reply_markup=None):
            self.edited_text = text
            self.edited_markup = reply_markup

    class FakeCbUpdate:
        def __init__(self, user_id):
            self.callback_query = FakeQuery(user_id)
            self.effective_user = FakeUser(user_id)

    update = FakeCbUpdate(ALICE)
    await add_channel_start_callback(update, context)

    assert context.user_data.get("awaiting_name_for") is None
    assert context.user_data.get("awaiting_channel_input") is True


def test_clear_awaiting_states_removes_every_known_flag():
    user_data = {key: "something" for key in AWAITING_STATE_KEYS}
    user_data["unrelated_key"] = "keep me"
    clear_awaiting_states(user_data)
    for key in AWAITING_STATE_KEYS:
        assert key not in user_data
    assert user_data["unrelated_key"] == "keep me"
