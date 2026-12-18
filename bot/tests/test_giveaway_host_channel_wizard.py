from __future__ import annotations

from types import SimpleNamespace

import pytest

from config import CONFIG
from services.channel_service import ChannelError
from handlers import giveaway_wizard as wizard
from security.callbacks import encode


HOST = 7301


class FakeMessage:
    def __init__(self):
        self.chat = SimpleNamespace(type="private")
        self.replies = []

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        self.replies.append((text, reply_markup))


class FakeQuery:
    def __init__(self, data):
        self.data = data
        self.message = FakeMessage()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


class FakeUpdate:
    def __init__(self, data=None):
        self.effective_user = SimpleNamespace(id=HOST, first_name="Host")
        self.effective_chat = SimpleNamespace(type="private")
        self.effective_message = FakeMessage()
        self.callback_query = FakeQuery(data) if data else None
        self.message = self.effective_message if data is None else None


class FakeHostChannelService:
    def __init__(self):
        self.added = []
        self.channels = []
        self.verification_error = None

    async def list_for_owner(self, user_id):
        return list(self.channels)

    async def add_channel(self, user_id, raw_ref):
        self.added.append((user_id, raw_ref))
        rec = SimpleNamespace(
            id="host_channel_1",
            type="GIVEAWAY_HOST_CHANNEL",
            data={"chat_id": -100111, "title": "Alpha Hosting"},
        )
        self.channels.append(rec)
        return rec

    async def verify_for_host(self, record_id, user_id):
        assert record_id == "host_channel_1"
        if self.verification_error is not None:
            raise self.verification_error
        return self.channels[0]


class FakeGiveawayService:
    async def create_giveaway(self, *args, **kwargs):
        raise AssertionError("Giveaway must not be created before setup is chosen")


class FakeContext:
    def __init__(self, bot_data, user_data=None):
        self.bot_data = bot_data
        self.user_data = user_data if user_data is not None else {}


@pytest.mark.asyncio
async def test_every_host_sees_hosting_channel_step_before_setup_mode():
    host_channels = FakeHostChannelService()
    context = FakeContext({
        "giveaway_service": FakeGiveawayService(),
        "giveaway_host_channel_service": host_channels,
        # No Premium service and no old Force Join service: free users
        # must still be required to choose their own publishing channel.
    })
    update = FakeUpdate()

    await wizard.start_wizard(update, context)

    assert "Connect the channel where you want to publish this giveaway" in update.effective_message.replies[-1][0]
    assert "gw_pending_create" not in context.user_data
    assert "setup_mode" not in update.effective_message.replies[-1][0].lower()
    markup = update.effective_message.replies[-1][1]
    callbacks = [button.callback_data for row in markup.inline_keyboard for button in row if button.callback_data]
    assert any(value.startswith("gw_host_add:") for value in callbacks)


@pytest.mark.asyncio
async def test_selected_destination_is_not_used_as_force_join_channel():
    host_channels = FakeHostChannelService()
    host_channels.channels.append(SimpleNamespace(
        id="host_channel_1",
        type="GIVEAWAY_HOST_CHANNEL",
        data={"chat_id": -100111, "title": "Alpha Hosting"},
    ))
    context = FakeContext({
        "giveaway_service": FakeGiveawayService(),
        "giveaway_host_channel_service": host_channels,
    }, {
        "gw_channel_session": "session123",
        "gw_channel_session_created_at": __import__("time").time(),
    })
    update = FakeUpdate(encode("gw_host_pick", "host_channel_1", "session123"))

    await wizard.host_channel_selected_callback(update, context)

    pending = context.user_data["gw_pending_create"]
    assert pending["channel_id"] == -100111
    assert pending["hosting_channel_record_id"] == "host_channel_1"
    assert pending["required_channels"] == [CONFIG.required_channel]
    assert pending["channel_id"] not in pending["required_channels"]
    assert pending["step"] == "setup_mode"


@pytest.mark.asyncio
async def test_link_input_connects_host_destination_without_changing_force_join():
    host_channels = FakeHostChannelService()
    user_data = {
        "gw_channel_session": "session123",
        "gw_channel_session_created_at": __import__("time").time(),
        "awaiting_giveaway_host_channel_input": True,
    }
    context = FakeContext({
        "giveaway_host_channel_service": host_channels,
        "anti_abuse": SimpleNamespace(allow_channel_connect=lambda user_id: True),
    }, user_data)
    update = FakeUpdate()
    update.effective_message.text = "https://t.me/alpha_hosting"

    handled = await wizard.handle_giveaway_host_channel_input_text(update, context)

    assert handled is True
    assert host_channels.added == [(HOST, "https://t.me/alpha_hosting")]
    assert "awaiting_giveaway_host_channel_input" not in context.user_data
    assert "gw_pending_create" not in context.user_data
    assert "force join settings were not changed" in update.effective_message.replies[-1][0].lower()


@pytest.mark.asyncio
async def test_missing_host_channel_service_fails_closed_instead_of_using_default_channel():
    context = FakeContext({"giveaway_service": FakeGiveawayService()})
    update = FakeUpdate()

    await wizard.start_wizard(update, context)

    assert "GIVEAWAY CHANNEL SETUP UNAVAILABLE" in update.effective_message.replies[-1][0]
    assert "gw_pending_create" not in context.user_data
    assert "setup_mode" not in update.effective_message.replies[-1][0].lower()


@pytest.mark.asyncio
async def test_final_creation_aborts_if_host_or_bot_loses_channel_admin_rights():
    import time

    host_channels = FakeHostChannelService()
    host_channels.channels.append(SimpleNamespace(
        id="host_channel_1",
        type="GIVEAWAY_HOST_CHANNEL",
        data={"chat_id": -100111, "title": "Alpha Hosting"},
    ))
    host_channels.verification_error = ChannelError("bot_not_admin")
    context = FakeContext({
        "giveaway_service": FakeGiveawayService(),
        "giveaway_host_channel_service": host_channels,
    }, {
        "gw_pending_create": {
            "host_id": HOST,
            "channel_id": -100111,
            "hosting_channel_record_id": "host_channel_1",
            "step": "creating",
            "created_at": time.time(),
            "creation_key": "creation-token",
        },
    })
    update = FakeUpdate(encode("gw_multi", "off", "creation-token"))

    await wizard._create_giveaway_from_pending(update, context, multi_vote_enabled=False)

    assert "gw_pending_create" not in context.user_data
    assert any("permissions changed" in (answer[0] or "").lower() for answer in update.callback_query.answers)
    assert "No giveaway was created" in update.callback_query.message.replies[-1][0]
