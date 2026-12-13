from __future__ import annotations
import time
import pytest
from services.giveaway_service import GiveawayService
from handlers import giveaway_wizard as wizard
from security.callbacks import encode


class FakeUser:
    def __init__(self, id_, first_name="Host"):
        self.id, self.first_name, self.username = id_, first_name, None


class FakeMessage:
    def __init__(self, user_id=777, text=""):
        self.from_user = FakeUser(user_id)
        self.text = text
        self.replies = []
        self.chat = type("Chat", (), {"type": "private"})()

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        self.replies.append((text, reply_markup))


class FakeUpdateMsg:
    def __init__(self, message, user_id=777):
        self.message = message
        self.effective_message = message
        self.effective_chat = message.chat
        self.effective_user = FakeUser(user_id)
        self.callback_query = None


class FakeQuery:
    def __init__(self, data, user_id=777):
        self.data = data
        self.message = FakeMessage(user_id)
        self.answers = []
    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


class FakeCallbackUpdate:
    def __init__(self, data, user_id=777):
        self.callback_query = FakeQuery(data, user_id)
        self.effective_user = FakeUser(user_id)
        self.effective_chat = type("Chat", (), {"type": "private"})()
        self.effective_message = self.callback_query.message
        self.message = None


class FakeBot:
    username = "TestVoteBot"
    async def get_chat(self, chat_id):
        raise RuntimeError("No Telegram API in unit test")


class FakeContext:
    def __init__(self, bot_data, user_data):
        self.bot_data, self.user_data, self.bot = bot_data, user_data, FakeBot()


HOST_ID = 777


async def _send_step(context, value):
    message = FakeMessage(HOST_ID, value)
    update = FakeUpdateMsg(message, HOST_ID)
    assert await wizard.handle_giveaway_details_text(update, context)
    return message.replies[-1][0] if message.replies else ""


@pytest.mark.asyncio
async def test_campaign_setup_validates_inputs_and_persists_end_time(records, audit):
    service = GiveawayService(records, audit)
    user_data = {}
    context = FakeContext({"giveaway_service": service}, user_data)
    # With no ChannelService, only the isolated test fallback is used.
    await wizard.start_wizard(FakeUpdateMsg(FakeMessage(HOST_ID), HOST_ID), context)
    assert not await service.list_by_host(HOST_ID)
    pending = user_data["gw_pending_create"]
    assert pending["step"] == "title"

    await _send_step(context, "A Community Giveaway")
    await _send_step(context, "Celebrating our community")
    await _send_step(context, "Gift voucher")
    before = time.time()
    await _send_step(context, "24h")
    await _send_step(context, "25")
    prompt = await _send_step(context, "2")

    assert "one vote per contestant" in prompt
    assert pending["min_votes"] == 25
    assert pending["max_winners"] == 2
    assert pending["end_time"] >= before + 86390
    assert pending["end_time"] <= time.time() + 86410
    assert not await service.list_by_host(HOST_ID)

    update = FakeCallbackUpdate(encode("gw_multi", "off"), HOST_ID)
    await wizard.multi_vote_setting_callback(update, context)
    records_created = await service.list_by_host(HOST_ID)
    assert len(records_created) == 1
    data = records_created[0].data
    assert data["title"] == "A Community Giveaway"
    assert data["description"] == "Celebrating our community"
    assert data["prize"] == "Gift voucher"
    assert data["min_votes"] == 25
    assert data["max_winners"] == 2
    assert data["multi_vote_enabled"] is False
    assert data["end_time"] > time.time()
    assert "gw_pending_create" not in user_data


@pytest.mark.asyncio
async def test_campaign_setup_rejects_invalid_duration_and_winner_count(records, audit):
    service = GiveawayService(records, audit)
    user_data = {}
    context = FakeContext({"giveaway_service": service}, user_data)
    await wizard.start_wizard(FakeUpdateMsg(FakeMessage(HOST_ID), HOST_ID), context)
    await _send_step(context, "Title Here")
    await _send_step(context, "skip")
    await _send_step(context, "skip")
    error = await _send_step(context, "5 minutes")
    assert "Invalid duration" in error
    assert user_data["gw_pending_create"]["step"] == "duration"
    await _send_step(context, "12h")
    await _send_step(context, "0")
    error = await _send_step(context, "25")
    assert "from 1 to 20" in error
    assert user_data["gw_pending_create"]["step"] == "max_winners"


@pytest.mark.asyncio
async def test_cancel_does_not_create_giveaway(records, audit):
    service = GiveawayService(records, audit)
    user_data = {}
    context = FakeContext({"giveaway_service": service}, user_data)
    await wizard.start_wizard(FakeUpdateMsg(FakeMessage(HOST_ID), HOST_ID), context)
    update = FakeCallbackUpdate(encode("gw_cancel"), HOST_ID)
    await wizard.cancel_giveaway_setup(update, context)
    assert "gw_pending_create" not in user_data
    assert await service.list_by_host(HOST_ID) == []


def test_duration_parser_bounds():
    assert wizard._duration_seconds("1h") == 3600
    assert wizard._duration_seconds("90d") == 90 * 86400
    assert wizard._duration_seconds("30m") is None
    assert wizard._duration_seconds("91d") is None
    assert wizard._duration_seconds("0h") is None
