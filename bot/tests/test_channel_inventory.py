from __future__ import annotations

from types import SimpleNamespace

import pytest
from telegram.error import Forbidden

from services.channel_inventory import (
    collect_channel_candidates,
    inspect_known_channels,
)


def record(**data):
    return SimpleNamespace(data=data)


def test_collects_and_deduplicates_all_durable_channel_sources():
    groups = {
        "TRACKED_CHAT": [
            record(chat_id="-1001", title="Tracked", username="tracked"),
            record(chat_id="-1002", title="Old tracked"),
        ],
        "CHANNEL": [
            record(chat_id=-1001, title="Connected duplicate"),
            record(chat_id="-1003", username="connected"),
        ],
        "GIVEAWAY": [
            record(channel_id="-1004", title="Campaign", required_channels=["-1002", "-1005"]),
        ],
        "MODERATION_ALERT": [record(chat_id="-1006", chat_title="Moderated")],
    }
    config = SimpleNamespace(voting_channel="-1007", required_channel="-1005")

    result = collect_channel_candidates(groups, config)
    by_ref = {item["chat_ref"]: item for item in result}

    assert set(by_ref) == {
        "-1001", "-1002", "-1003", "-1004", "-1005", "-1006", "-1007"
    }
    assert by_ref["-1001"]["sources"] == ["connected channel", "membership tracking"]
    assert by_ref["-1002"]["title"] == "Old tracked"
    assert by_ref["-1003"]["username"] == "connected"
    assert by_ref["-1007"]["sources"] == ["bootstrap"]


@pytest.mark.asyncio
async def test_inspects_live_bot_membership_with_bounded_api_calls():
    groups = {
        "TRACKED_CHAT": [
            record(chat_id="-1001", title="Admin chat"),
            record(chat_id="-1002", title="Member chat"),
            record(chat_id="-1003", title="Removed chat"),
            record(chat_id="-1004", title="Unknown chat"),
        ]
    }
    config = SimpleNamespace(voting_channel=None, required_channel=None)

    class FakeBot:
        id = 90001

        async def get_chat_member(self, chat_id, user_id):
            assert user_id == self.id
            if chat_id == -1001:
                return SimpleNamespace(status="administrator")
            if chat_id == -1002:
                return SimpleNamespace(status="member")
            if chat_id == -1003:
                return SimpleNamespace(status="kicked")
            raise Forbidden("not accessible")

    result = await inspect_known_channels(FakeBot(), groups, config)
    by_ref = {item["chat_ref"]: item for item in result}

    assert by_ref["-1001"]["status"] == "ADMIN"
    assert by_ref["-1002"]["status"] == "MEMBER"
    assert by_ref["-1003"]["status"] == "REMOVED"
    assert by_ref["-1004"]["status"] == "UNKNOWN"
    assert by_ref["-1004"]["detail"] == "Forbidden"


@pytest.mark.asyncio
async def test_restricted_member_is_reported_from_is_member_flag():
    groups = {"TRACKED_CHAT": [record(chat_id="-1008")]}
    config = SimpleNamespace(voting_channel=None, required_channel=None)

    class FakeBot:
        id = 90001

        async def get_chat_member(self, chat_id, user_id):
            return SimpleNamespace(status="restricted", is_member=True)

    result = await inspect_known_channels(FakeBot(), groups, config)
    assert result[0]["status"] == "MEMBER"


@pytest.mark.asyncio
async def test_inventory_resolves_bot_id_when_not_cached():
    groups = {"TRACKED_CHAT": [record(chat_id="-1009")]}
    config = SimpleNamespace(voting_channel=None, required_channel=None)

    class FakeBot:
        async def get_me(self):
            return SimpleNamespace(id=90123)

        async def get_chat_member(self, chat_id, user_id):
            assert user_id == 90123
            return SimpleNamespace(status="creator")

    result = await inspect_known_channels(FakeBot(), groups, config)
    assert result[0]["status"] == "ADMIN"
