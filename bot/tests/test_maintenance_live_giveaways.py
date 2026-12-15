from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram.ext import ApplicationHandlerStop

from main import (
    _maintenance_allows_live_giveaway_update,
    maintenance_guard,
)


@pytest.mark.parametrize(
    "command",
    [
        "/start",
        "/start giveaway_123",
        "/start g1",
        "/join giveaway_123",
        "/mygiveaways",
        "/dashboard",
        "/publish",
        "/addvote 1",
        "/removevote 1",
        "/undo",
        "/end",
        "/leaderboard",
        "/cancel",
    ],
)
def test_maintenance_allows_commands_needed_for_live_giveaways(command):
    update = SimpleNamespace(
        callback_query=None,
        effective_message=SimpleNamespace(text=command),
    )
    context = SimpleNamespace(user_data={})
    assert _maintenance_allows_live_giveaway_update(update, context) is True


@pytest.mark.parametrize(
    "callback",
    [
        "check_membership",
        "check_giveaway_membership:g1",
        "vote:g1:p1",
        "vote_confirm:g1:p1",
        "vote_membership:g1:p1",
        "h_votes:g1",
        "h_end:g1",
        "tiepick:g1:p1",
        "pg_dash:g1",
        "pg_end:g1",
        "pp_addv:g1:p1",
    ],
)
def test_maintenance_allows_live_campaign_callbacks(callback):
    update = SimpleNamespace(
        callback_query=SimpleNamespace(data=callback),
        effective_message=None,
    )
    assert _maintenance_allows_live_giveaway_update(update, SimpleNamespace(user_data={})) is True


@pytest.mark.parametrize(
    "command",
    ["/creategiveaway", "/admin maintenance on", "/premium", "/channels", "/payments"],
)
def test_maintenance_blocks_new_setup_and_configuration_commands(command):
    update = SimpleNamespace(
        callback_query=None,
        effective_message=SimpleNamespace(text=command),
    )
    assert _maintenance_allows_live_giveaway_update(update, SimpleNamespace(user_data={})) is False


@pytest.mark.parametrize(
    "command",
    ["/start creategiveaway", "/start newgiveaway", "/start channels"],
)
def test_maintenance_blocks_setup_and_channel_start_deep_links(command):
    update = SimpleNamespace(
        callback_query=None,
        effective_message=SimpleNamespace(text=command),
    )
    assert _maintenance_allows_live_giveaway_update(update, SimpleNamespace(user_data={})) is False


@pytest.mark.parametrize("callback", ["gw_create", "gw_setup_mode:token", "ch_add"])
def test_maintenance_blocks_new_wizard_and_channel_callbacks(callback):
    update = SimpleNamespace(
        callback_query=SimpleNamespace(data=callback),
        effective_message=None,
    )
    assert _maintenance_allows_live_giveaway_update(update, SimpleNamespace(user_data={})) is False


def test_maintenance_allows_an_already_started_participant_name_entry():
    update = SimpleNamespace(
        callback_query=None,
        effective_message=SimpleNamespace(text="Aarav"),
    )
    context = SimpleNamespace(user_data={"awaiting_name_for": "giveaway_123"})
    assert _maintenance_allows_live_giveaway_update(update, context) is True


def test_maintenance_does_not_allow_unrelated_free_text():
    update = SimpleNamespace(
        callback_query=None,
        effective_message=SimpleNamespace(text="hello"),
    )
    assert _maintenance_allows_live_giveaway_update(update, SimpleNamespace(user_data={})) is False


@pytest.mark.asyncio
async def test_maintenance_guard_returns_without_stopping_live_vote_callback():
    query = SimpleNamespace(data="vote:g1:p1", answer=AsyncMock())
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=501),
        channel_post=None,
        callback_query=query,
        effective_message=None,
    )

    class Settings:
        maintenance_enabled = True

    class Permissions:
        def is_bot_admin(self, user_id):
            return False

    context = SimpleNamespace(
        bot_data={"bot_settings": Settings(), "permissions": Permissions()},
        user_data={},
    )

    await maintenance_guard(update, context)
    query.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_maintenance_guard_stops_new_giveaway_creation_with_clear_notice():
    replies = []
    message = SimpleNamespace(
        text="/creategiveaway",
        reply_text=lambda text: _reply(replies, text),
    )
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=502),
        channel_post=None,
        callback_query=None,
        effective_message=message,
    )

    class Settings:
        maintenance_enabled = True

    class Permissions:
        def is_bot_admin(self, user_id):
            return False

    context = SimpleNamespace(
        bot_data={"bot_settings": Settings(), "permissions": Permissions()},
        user_data={},
    )

    with pytest.raises(ApplicationHandlerStop):
        await maintenance_guard(update, context)
    assert replies
    assert "Existing live giveaways remain available" in replies[0]


async def _reply(replies, text):
    replies.append(text)
