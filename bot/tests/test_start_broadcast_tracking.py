from __future__ import annotations

from types import SimpleNamespace

import pytest

from handlers.start import _track_bot_user


@pytest.mark.asyncio
async def test_start_tracking_does_not_add_group_only_users_to_dm_broadcast(records):
    context = SimpleNamespace(bot_data={"records": records})
    user = SimpleNamespace(id=5151, username="group_only", first_name="Group", last_name="Only")

    await _track_bot_user(context, user, chat_type="supergroup")

    assert await records.find_one("BOT_USER", user_id=5151) is None
