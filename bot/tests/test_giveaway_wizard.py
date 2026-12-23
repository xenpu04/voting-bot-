from __future__ import annotations
import time
from types import SimpleNamespace

import pytest

from telegram.error import BadRequest

from config import CONFIG
from services.giveaway_service import GiveawayService, ActiveGiveawayConflict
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

    def __init__(self):
        self.sent = []

    async def get_chat(self, chat_id):
        raise RuntimeError("No Telegram API in unit test")

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(message_id=len(self.sent) + 500)


class FakeHostChannelService:
    def __init__(self):
        self.channel = SimpleNamespace(
            id="test-host-channel",
            type="GIVEAWAY_HOST_CHANNEL",
            data={"chat_id": -100777, "title": "Test Hosting Channel"},
        )

    async def list_for_owner(self, user_id):
        return [self.channel]

    async def verify_for_host(self, channel_record_id, user_id):
        assert channel_record_id == self.channel.id
        return self.channel

    async def get_owned(self, channel_record_id, user_id):
        return self.channel if channel_record_id == self.channel.id else None


class FakeContext:
    def __init__(self, bot_data, user_data):
        self.bot_data, self.user_data, self.bot = bot_data, user_data, FakeBot()
        self.bot_data.setdefault("giveaway_host_channel_service", FakeHostChannelService())


HOST_ID = 777


async def _start_wizard(context):
    update = FakeUpdateMsg(FakeMessage(HOST_ID), HOST_ID)
    await wizard.start_wizard(update, context)
    session_key = context.user_data["gw_channel_session"]
    pick = FakeCallbackUpdate(
        encode("gw_host_pick", "test-host-channel", session_key),
        HOST_ID,
    )
    await wizard.host_channel_selected_callback(pick, context)
    return pick


async def _select_full_setup(context):
    token = context.user_data["gw_pending_create"]["creation_key"]
    update = FakeCallbackUpdate(encode("gw_setup_mode", "full", token), HOST_ID)
    await wizard.giveaway_setup_mode_callback(update, context)


async def _send_step(context, value):
    message = FakeMessage(HOST_ID, value)
    update = FakeUpdateMsg(message, HOST_ID)
    assert await wizard.handle_giveaway_details_text(update, context)
    return message.replies[-1][0] if message.replies else ""


async def _skip_step(context, step):
    token = context.user_data["gw_pending_create"]["creation_key"]
    update = FakeCallbackUpdate(encode("gw_skip", step, token), HOST_ID)
    await wizard.giveaway_skip_callback(update, context)


async def _select_self_vote(context, mode):
    token = context.user_data["gw_pending_create"]["creation_key"]
    update = FakeCallbackUpdate(encode("gw_self_vote", mode, token), HOST_ID)
    await wizard.self_vote_setting_callback(update, context)


@pytest.mark.asyncio
async def test_campaign_setup_validates_inputs_and_persists_end_time(records, audit):
    service = GiveawayService(records, audit)
    user_data = {}
    context = FakeContext({"giveaway_service": service}, user_data)
    # The helper explicitly selects a test hosting channel before setup.
    await _start_wizard(context)
    assert not await service.list_by_host(HOST_ID)
    pending = user_data["gw_pending_create"]
    assert pending["step"] == "setup_mode"
    await _select_full_setup(context)
    assert pending["step"] == "title"

    await _send_step(context, "A Community Giveaway")
    await _send_step(context, "Celebrating our community")
    await _send_step(context, "Gift voucher")
    before = time.time()
    await _send_step(context, "24h")
    await _send_step(context, "25")
    prompt = await _send_step(context, "2")

    assert "one vote for each contestant" in prompt
    assert "one vote total" in prompt
    assert "Self-voting is a separate setting" in prompt
    assert pending["min_votes"] == 25
    assert pending["max_winners"] == 2
    assert pending["end_time"] >= before + 86390
    assert pending["end_time"] <= time.time() + 86410
    assert not await service.list_by_host(HOST_ID)

    token = user_data["gw_pending_create"]["creation_key"]
    update = FakeCallbackUpdate(encode("gw_multi", "off", token), HOST_ID)
    await wizard.multi_vote_setting_callback(update, context)
    assert pending["step"] == "self_voting"
    await _select_self_vote(context, "off")
    records_created = await service.list_by_host(HOST_ID)
    assert len(records_created) == 1
    data = records_created[0].data
    assert data["title"] == "A Community Giveaway"
    assert data["description"] == "Celebrating our community"
    assert data["prize"] == "Gift voucher"
    assert data["min_votes"] == 25
    assert data["max_winners"] == 2
    assert data["multi_vote_enabled"] is False
    assert data["channel_id"] == -100777
    assert data["hosting_channel_record_id"] == "test-host-channel"
    assert str(data["channel_id"]) not in {str(channel) for channel in data["required_channels"]}
    assert data["end_time"] > time.time()
    assert "gw_pending_create" not in user_data


@pytest.mark.asyncio
async def test_campaign_setup_rejects_invalid_duration_and_winner_count(records, audit):
    service = GiveawayService(records, audit)
    user_data = {}
    context = FakeContext({"giveaway_service": service}, user_data)
    await _start_wizard(context)
    await _select_full_setup(context)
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
    await _start_wizard(context)
    token = user_data["gw_pending_create"]["creation_key"]
    update = FakeCallbackUpdate(encode("gw_cancel", "setup_mode", token), HOST_ID)
    await wizard.cancel_giveaway_setup(update, context)
    assert "gw_pending_create" not in user_data
    assert await service.list_by_host(HOST_ID) == []


def test_duration_parser_bounds():
    assert wizard._duration_seconds("1h") == 3600
    assert wizard._duration_seconds("90d") == 90 * 86400
    assert wizard._duration_seconds("30m") is None
    assert wizard._duration_seconds("91d") is None
    assert wizard._duration_seconds("0h") is None



@pytest.mark.asyncio
async def test_full_setup_can_skip_optional_fields_and_manual_duration(records, audit):
    service = GiveawayService(records, audit)
    user_data = {}
    context = FakeContext({"giveaway_service": service}, user_data)
    await _start_wizard(context)
    await _select_full_setup(context)
    pending = user_data["gw_pending_create"]

    await _send_step(context, "Simple Giveaway")
    assert pending["step"] == "description"
    await _skip_step(context, "description")
    assert pending["description"] == ""
    assert pending["step"] == "prize"
    await _skip_step(context, "prize")
    assert pending["prize"] == ""
    assert pending["step"] == "duration"
    await _skip_step(context, "duration")
    assert pending["end_time"] is None
    assert pending["step"] == "min_votes"
    await _skip_step(context, "min_votes")
    assert pending["min_votes"] == 0
    assert pending["step"] == "max_winners"
    await _skip_step(context, "max_winners")
    assert pending["max_winners"] == 1
    assert pending["step"] == "voting"

    token = user_data["gw_pending_create"]["creation_key"]
    update = FakeCallbackUpdate(encode("gw_multi", "on", token), HOST_ID)
    await wizard.multi_vote_setting_callback(update, context)
    assert pending["step"] == "self_voting"
    await _select_self_vote(context, "on")
    created = await service.list_by_host(HOST_ID)
    assert len(created) == 1
    assert created[0].data["title"] == "Simple Giveaway"
    assert created[0].data["description"] == ""
    assert created[0].data["prize"] == ""
    assert created[0].data["end_time"] is None
    assert created[0].data["min_votes"] == 0
    assert created[0].data["max_winners"] == 1
    assert created[0].data["multi_vote_enabled"] is True
    assert created[0].data["allow_self_vote"] is True


@pytest.mark.asyncio
async def test_quick_link_creates_manual_giveaway_without_details(records, audit):
    service = GiveawayService(records, audit)
    user_data = {}
    context = FakeContext({"giveaway_service": service}, user_data)
    await _start_wizard(context)

    token = user_data["gw_pending_create"]["creation_key"]
    update = FakeCallbackUpdate(encode("gw_setup_mode", "quick", token), HOST_ID)
    await wizard.giveaway_setup_mode_callback(update, context)

    # Quick Link now pauses for an explicit Multi Voting ON/OFF choice.
    assert await service.list_by_host(HOST_ID) == []
    assert user_data["gw_pending_create"]["step"] == "voting"
    prompt, keyboard = update.callback_query.message.replies[-1]
    assert "Multi ON" in prompt and "Multi OFF" in prompt

    choose = FakeCallbackUpdate(encode("gw_multi", "on", token), HOST_ID)
    await wizard.multi_vote_setting_callback(choose, context)
    created = await service.list_by_host(HOST_ID)
    assert len(created) == 1
    rec = created[0]
    assert rec.data["title"] == "Host's Giveaway"
    assert rec.data["description"] == ""
    assert rec.data["prize"] == ""
    assert rec.data["end_time"] is None
    assert rec.data["min_votes"] == 0
    assert rec.data["max_winners"] == 1
    assert rec.data["multi_vote_enabled"] is True
    assert rec.data["allow_self_vote"] is True
    assert "gw_pending_create" not in user_data

    reply_text = choose.callback_query.message.replies[-1][0]
    assert f"https://t.me/TestVoteBot?start={rec.id}" in reply_text
    assert "Manual" in reply_text
    assert len(context.bot.sent) == 1
    announcement = context.bot.sent[0]
    assert announcement["chat_id"] == -100777
    assert "Tap below to enter the giveaway." in announcement["text"]
    assert f"https://t.me/TestVoteBot?start={rec.id}" in announcement["reply_markup"].inline_keyboard[0][0].url
    stored = await service.get(rec.id)
    assert stored.data["announcement_status"] == "sent"
    assert stored.data["announcement_message_id"] == 501

@pytest.mark.asyncio
async def test_quick_link_can_choose_multi_voting_off_and_back(records, audit):
    service = GiveawayService(records, audit)
    user_data = {}
    context = FakeContext({"giveaway_service": service}, user_data)
    await _start_wizard(context)
    token = user_data["gw_pending_create"]["creation_key"]

    quick = FakeCallbackUpdate(encode("gw_setup_mode", "quick", token), HOST_ID)
    await wizard.giveaway_setup_mode_callback(quick, context)
    back = FakeCallbackUpdate(encode("gw_back", "voting", token), HOST_ID)
    await wizard.giveaway_back_callback(back, context)
    assert user_data["gw_pending_create"]["step"] == "setup_mode"
    assert "Choose how you want to create" in back.callback_query.message.replies[-1][0]
    assert await service.list_by_host(HOST_ID) == []

    quick_again = FakeCallbackUpdate(encode("gw_setup_mode", "quick", token), HOST_ID)
    await wizard.giveaway_setup_mode_callback(quick_again, context)
    off = FakeCallbackUpdate(encode("gw_multi", "off", token), HOST_ID)
    await wizard.multi_vote_setting_callback(off, context)
    created = await service.list_by_host(HOST_ID)
    assert len(created) == 1
    assert created[0].data["multi_vote_enabled"] is False
    assert created[0].data["allow_self_vote"] is True


@pytest.mark.asyncio
async def test_back_preserves_previous_values_and_old_skip_button_is_ignored(records, audit):
    service = GiveawayService(records, audit)
    user_data = {}
    context = FakeContext({"giveaway_service": service}, user_data)
    await _start_wizard(context)
    await _select_full_setup(context)

    await _send_step(context, "Back Test Giveaway")
    await _send_step(context, "Original description")
    pending = user_data["gw_pending_create"]
    assert pending["step"] == "prize"
    assert pending["description"] == "Original description"

    token = pending["creation_key"]
    stale = FakeCallbackUpdate(encode("gw_skip", "description", token), HOST_ID)
    await wizard.giveaway_skip_callback(stale, context)
    assert pending["step"] == "prize"
    assert pending["description"] == "Original description"
    assert any(alert for _, alert in stale.callback_query.answers)

    back = FakeCallbackUpdate(encode("gw_back", "prize", token), HOST_ID)
    await wizard.giveaway_back_callback(back, context)
    assert pending["step"] == "description"
    assert pending["description"] == "Original description"

    await _send_step(context, "Updated description")
    assert pending["step"] == "prize"
    assert pending["description"] == "Updated description"


@pytest.mark.asyncio
async def test_giveaway_creation_key_prevents_duplicate_records(records, audit):
    service = GiveawayService(records, audit)
    config = {
        "title": "Idempotent Giveaway",
        "end_time": None,
        "creation_key": "wizard-test-token",
    }
    first = await service.create_giveaway(HOST_ID, -100111, config)
    second = await service.create_giveaway(HOST_ID, -100111, config)
    assert first.id == second.id
    assert len(await service.list_by_host(HOST_ID)) == 1



@pytest.mark.asyncio
async def test_button_from_previous_setup_session_cannot_create_new_giveaway(records, audit):
    service = GiveawayService(records, audit)
    user_data = {}
    context = FakeContext({"giveaway_service": service}, user_data)

    await _start_wizard(context)
    old_token = user_data["gw_pending_create"]["creation_key"]

    # Re-starting the wizard gives the host a fresh session token.
    await _start_wizard(context)
    current = user_data["gw_pending_create"]
    assert current["creation_key"] != old_token

    stale = FakeCallbackUpdate(encode("gw_setup_mode", "quick", old_token), HOST_ID)
    await wizard.giveaway_setup_mode_callback(stale, context)

    assert await service.list_by_host(HOST_ID) == []
    assert user_data["gw_pending_create"]["creation_key"] == current["creation_key"]
    assert current["step"] == "setup_mode"
    assert any(alert for _, alert in stale.callback_query.answers)


@pytest.mark.asyncio
async def test_only_one_active_giveaway_per_channel_and_channel_can_be_reused_after_end(records, audit):
    service = GiveawayService(records, audit)
    first = await service.create_giveaway(
        HOST_ID, -100777,
        {"title": "First", "creation_key": "first-session"},
    )

    with pytest.raises(ActiveGiveawayConflict) as exc:
        await service.create_giveaway(
            HOST_ID, -100777,
            {"title": "Second", "creation_key": "second-session"},
        )
    assert exc.value.giveaway_id == first.id
    assert len(await service.list_active()) == 1

    ended = await service.end_giveaway(first.id, HOST_ID, "host_ended")
    assert ended is not None
    second = await service.create_giveaway(
        HOST_ID, -100777,
        {"title": "Second", "creation_key": "second-session"},
    )
    assert second.id != first.id
    assert len(await service.list_active()) == 1


@pytest.mark.asyncio
async def test_active_channel_guard_is_atomic_for_concurrent_creations(records, audit):
    import asyncio

    service = GiveawayService(records, audit)

    async def create(index):
        return await service.create_giveaway(
            HOST_ID, -100777,
            {"title": f"Concurrent {index}", "creation_key": f"concurrent-{index}"},
        )

    results = await asyncio.gather(*(create(i) for i in range(12)), return_exceptions=True)
    created = [item for item in results if not isinstance(item, Exception)]
    conflicts = [item for item in results if isinstance(item, ActiveGiveawayConflict)]
    assert len(created) == 1
    assert len(conflicts) == 11
    assert len(await service.list_active()) == 1


@pytest.mark.asyncio
async def test_channel_guard_detects_legacy_active_giveaway_records(records, audit):
    legacy = await records.save(
        "GIVEAWAY",
        {"host_id": HOST_ID, "channel_id": -100777, "state": "ACTIVE"},
        status="active",
    )
    service = GiveawayService(records, audit)

    with pytest.raises(ActiveGiveawayConflict) as exc:
        await service.create_giveaway(
            HOST_ID, -100777,
            {"title": "Must not duplicate", "creation_key": "legacy-conflict"},
        )
    assert exc.value.giveaway_id == legacy.id


@pytest.mark.asyncio
async def test_active_channel_guard_normalizes_string_and_integer_chat_ids(records, audit):
    await records.save(
        "GIVEAWAY",
        {"host_id": 900, "channel_id": "-100777", "state": "ACTIVE"},
        status="active",
    )
    service = GiveawayService(records, audit)

    with pytest.raises(ActiveGiveawayConflict):
        await service.create_giveaway(
            901, -100777,
            {"title": "Must be blocked", "creation_key": "normalized-conflict"},
        )


@pytest.mark.asyncio
async def test_different_hosts_can_run_giveaways_in_different_channels(records, audit):
    service = GiveawayService(records, audit)

    first = await service.create_giveaway(
        900, -100111,
        {"title": "Alpha Giveaway", "creation_key": "alpha-channel"},
    )
    second = await service.create_giveaway(
        901, -100222,
        {"title": "Beta Giveaway", "creation_key": "beta-channel"},
    )

    assert first.id != second.id
    assert first.data["channel_id"] == -100111
    assert second.data["channel_id"] == -100222
    assert len(await service.list_active()) == 2


@pytest.mark.asyncio
async def test_active_channel_conflicts_report_without_ending_campaigns(records, audit):
    service = GiveawayService(records, audit)
    first = await records.save(
        "GIVEAWAY",
        {"host_id": 900, "channel_id": "-100777", "state": "ACTIVE", "title": "Old Alpha"},
        status="active",
    )
    second = await records.save(
        "GIVEAWAY",
        {"host_id": 901, "channel_id": -100777, "state": "ACTIVE", "title": "Old Beta"},
        status="ACTIVE",
    )

    conflicts = await service.active_channel_conflicts()

    assert list(conflicts) == ["-100777"]
    assert {item.id for item in conflicts["-100777"]} == {first.id, second.id}
    assert (await service.get(first.id)).data["state"] == "ACTIVE"
    assert (await service.get(second.id)).data["state"] == "ACTIVE"


@pytest.mark.asyncio
async def test_force_join_channel_is_never_used_as_hosting_destination():
    user_data = {}
    context = FakeContext({"giveaway_service": SimpleNamespace()}, user_data)
    context.bot_data["premium_service"] = SimpleNamespace(is_active=lambda _uid: _return_true())
    context.bot_data["channel_service"] = SimpleNamespace(
        get_owned=lambda _record_id, _uid: _return_record(
            SimpleNamespace(data={"chat_id": -100888})
        )
    )
    context.bot_data["giveaway_host_channel_service"] = FakeHostChannelService()
    session_key = "forcejoin-isolated"
    context.user_data["gw_channel_session"] = session_key
    context.user_data["gw_channel_session_created_at"] = time.time()
    context.user_data["gw_pending_host_channel_id"] = "test-host-channel"

    update = FakeCallbackUpdate(encode("gw_join_pick", "force-join-record", session_key), HOST_ID)
    await wizard.join_channel_selected_callback(update, context)

    pending = context.user_data["gw_pending_create"]
    assert pending["channel_id"] == -100777
    assert pending["hosting_channel_record_id"] == "test-host-channel"
    assert pending["required_channels"] == [-100888]


async def _return_true():
    return True


async def _return_record(record):
    return record



@pytest.mark.asyncio
async def test_giveaway_records_its_host_channel_owner(records, audit):
    service = GiveawayService(records, audit)
    rec = await service.create_giveaway(
        HOST_ID, -100777,
        {
            "title": "Owned channel",
            "creation_key": "owner-snapshot",
            "hosting_channel_owner_id": HOST_ID,
        },
    )
    assert rec.data["host_id"] == HOST_ID
    assert rec.data["channel_owner_id"] == HOST_ID


@pytest.mark.asyncio
async def test_giveaway_creation_rejects_a_different_host_channel_owner(records, audit):
    from services.giveaway_service import HostChannelOwnershipConflict

    service = GiveawayService(records, audit)
    with pytest.raises(HostChannelOwnershipConflict):
        await service.create_giveaway(
            HOST_ID, -100777,
            {
                "title": "Wrong owner",
                "creation_key": "owner-mismatch",
                "hosting_channel_owner_id": HOST_ID + 1,
            },
        )
    assert await service.list_active() == []


@pytest.mark.asyncio
async def test_legacy_host_channel_owner_mismatch_is_reported_without_mutation(records, audit):
    host_channel = await records.save(
        "GIVEAWAY_HOST_CHANNEL",
        {"owner_id": 8899096580, "chat_id": -100777, "title": "Shared channel"},
        status="active",
    )
    legacy = await records.save(
        "GIVEAWAY",
        {
            "host_id": 8157414847,
            "channel_id": -100777,
            "hosting_channel_record_id": host_channel.id,
            "state": "ACTIVE",
            "title": "Legacy mismatch",
        },
        status="ACTIVE",
    )
    service = GiveawayService(records, audit)

    conflicts = await service.active_host_channel_ownership_conflicts()

    assert len(conflicts) == 1
    assert conflicts[0]["giveaway_id"] == legacy.id
    assert conflicts[0]["host_id"] == 8157414847
    assert conflicts[0]["channel_owner_id"] == 8899096580
    assert conflicts[0]["reason"] == "host_owner_mismatch"
    assert (await service.get(legacy.id)).data["state"] == "ACTIVE"



class ExpiredCallbackAckQuery(FakeQuery):
    async def answer(self, text=None, show_alert=False):
        raise BadRequest(
            "Query is too old and response timeout expired or query id is invalid"
        )


@pytest.mark.asyncio
async def test_expired_channel_input_callback_ack_does_not_abort_prompt():
    user_data = {
        "gw_channel_session": "session-expired-ack",
        "gw_channel_session_created_at": time.time(),
    }
    context = FakeContext({}, user_data)
    query = ExpiredCallbackAckQuery(encode("gw_host_input", "session-expired-ack"), HOST_ID)
    update = SimpleNamespace(callback_query=query, effective_user=FakeUser(HOST_ID))

    await wizard.start_giveaway_host_channel_input_callback(update, context)

    assert user_data["awaiting_giveaway_host_channel_input"] is True
    assert len(query.message.replies) == 1
    assert "channel" in query.message.replies[0][0].casefold()


@pytest.mark.asyncio
async def test_expired_cancel_callback_ack_still_returns_to_channel_picker():
    user_data = {
        "gw_channel_session": "session-cancel-expired-ack",
        "gw_channel_session_created_at": time.time(),
        "awaiting_giveaway_host_channel_input": True,
    }
    context = FakeContext({}, user_data)
    query = ExpiredCallbackAckQuery(
        encode("gw_host_input_cancel", "session-cancel-expired-ack"), HOST_ID
    )
    update = SimpleNamespace(callback_query=query, effective_user=FakeUser(HOST_ID))

    await wizard.cancel_giveaway_host_channel_input_callback(update, context)

    assert "awaiting_giveaway_host_channel_input" not in user_data
    assert len(query.message.replies) == 1
    assert query.message.replies[0][1] is not None
