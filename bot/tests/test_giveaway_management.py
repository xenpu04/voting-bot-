"""Host giveaway picker filters ended campaigns and disambiguates repeated titles."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from handlers import giveaway as giveaway_handlers
from handlers import pickers as picker_handlers
from security.callbacks import decode, encode
from services.giveaway_service import GiveawayService
from utils.keyboards import giveaway_picker


class _FakeQuery:
    def __init__(self, data, user_id):
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.answers = []
        self.edited_text = None
        self.edited_markup = None

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text, parse_mode=None, reply_markup=None):
        self.edited_text = text
        self.edited_markup = reply_markup


class _FakeUpdate:
    def __init__(self, query, user_id):
        self.callback_query = query
        self.effective_user = SimpleNamespace(id=user_id)


class _FakeContext:
    def __init__(self, giveaway_service):
        self.bot_data = {"giveaway_service": giveaway_service}


class _FakeMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, parse_mode=None):
        self.replies.append(text)


class _CommandUpdate:
    def __init__(self, user_id):
        self.effective_user = SimpleNamespace(id=user_id)
        self.message = _FakeMessage()


@pytest.mark.asyncio
async def test_active_host_list_excludes_ended_and_other_host_giveaways(records, audit):
    service = GiveawayService(records, audit)
    first = await service.create_giveaway(111, -100111, {"title": "ONCO's Giveaway"})
    second = await service.create_giveaway(111, -100112, {"title": "ONCO's Giveaway"})
    await service.create_giveaway(222, -100113, {"title": "Another host"})
    await service.end_giveaway(first.id, 111, reason="host_ended")

    active = await service.list_active_by_host(111)

    assert [item.id for item in active] == [second.id]
    assert all(item.data["state"] == "ACTIVE" for item in active)


@pytest.mark.asyncio
async def test_giveaway_picker_distinguishes_same_titles(records, audit):
    service = GiveawayService(records, audit)
    first = await service.create_giveaway(111, -100111, {"title": "ONCO's Giveaway"})
    second = await service.create_giveaway(111, -100112, {"title": "ONCO's Giveaway"})
    active = await service.list_active_by_host(111)

    keyboard = giveaway_picker(active, "pg_dash")
    buttons = [row[0] for row in keyboard.inline_keyboard[:-1]]

    assert len(buttons) == 2
    assert len({button.text for button in buttons}) == 2
    assert all(button.text.startswith("🟢 ONCO's Giveaway · #") for button in buttons)
    callback_ids = {decode(button.callback_data)[1][0] for button in buttons}
    assert callback_ids == {first.id, second.id}


@pytest.mark.asyncio
async def test_manage_menu_uses_only_active_giveaways_and_unique_labels(records, audit):
    service = GiveawayService(records, audit)
    ended = await service.create_giveaway(111, -100111, {"title": "ONCO's Giveaway"})
    first = await service.create_giveaway(111, -100112, {"title": "ONCO's Giveaway"})
    second = await service.create_giveaway(111, -100113, {"title": "ONCO's Giveaway"})
    await service.end_giveaway(ended.id, 111, reason="host_ended")

    query = _FakeQuery(encode("gw_manage"), 111)
    await picker_handlers.giveaways_menu_action_callback(
        _FakeUpdate(query, 111), _FakeContext(service)
    )

    assert "Pick a giveaway to manage" in query.edited_text
    buttons = [row[0] for row in query.edited_markup.inline_keyboard[:-1]]
    assert len(buttons) == 2
    assert all(ended.id not in button.callback_data for button in buttons)
    assert {decode(button.callback_data)[1][0] for button in buttons} == {first.id, second.id}
    assert len({button.text for button in buttons}) == 2


@pytest.mark.asyncio
async def test_stale_ended_giveaway_button_refreshes_running_list(records, audit):
    service = GiveawayService(records, audit)
    ended = await service.create_giveaway(111, -100111, {"title": "Ended giveaway"})
    still_running = await service.create_giveaway(111, -100112, {"title": "Running giveaway"})
    await service.end_giveaway(ended.id, 111, reason="host_ended")

    query = _FakeQuery(encode("pg_dash", ended.id), 111)
    await picker_handlers.giveaway_selected_callback(
        _FakeUpdate(query, 111), _FakeContext(service)
    )

    assert "has ended" in query.edited_text
    assert len(query.edited_markup.inline_keyboard) == 2
    refreshed = query.edited_markup.inline_keyboard[0][0]
    assert decode(refreshed.callback_data)[1][0] == still_running.id
    assert any(alert for _text, alert in query.answers)


@pytest.mark.asyncio
async def test_my_giveaways_command_shows_only_running_campaigns(records, audit):
    service = GiveawayService(records, audit)
    ended = await service.create_giveaway(111, -100111, {"title": "Same title"})
    running = await service.create_giveaway(111, -100112, {"title": "Same title"})
    await service.end_giveaway(ended.id, 111, reason="host_ended")

    update = _CommandUpdate(111)
    await giveaway_handlers.my_giveaways_cmd(update, _FakeContext(service))

    assert len(update.message.replies) == 1
    output = update.message.replies[0]
    assert "YOUR RUNNING GIVEAWAYS" in output
    assert "Same title" in output
    assert ended.id[-6:] not in output
    assert running.id[-6:] in output
