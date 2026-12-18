from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


def test_owner_panel_has_one_compact_users_and_operations_entry():
    from utils.keyboards import owner_panel_keyboard

    keyboard = owner_panel_keyboard()
    actions = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert actions.count("owner_panel:users") == 1
    assert actions.count("owner_panel:operations") == 1
    assert "owner_panel:maintenance_on" not in actions
    assert "owner_panel:maintenance_off" not in actions
    assert len(actions) == len(set(actions))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("callback", "expected_state"),
    [
        ("owner_user:lookup", "user"),
        ("owner_user:grant", "premium_grant"),
        ("owner_user:revoke", "premium_revoke"),
        ("owner_user:ban", "ban"),
        ("owner_user:unban", "unban"),
    ],
)
async def test_main_owner_can_arm_user_access_actions(monkeypatch, callback, expected_state):
    from handlers import owner as owner_handlers

    monkeypatch.setattr(owner_handlers, "CONFIG", SimpleNamespace(owner_id=7001))
    replies = []

    class FakeMessage:
        chat = SimpleNamespace(type="private")

        async def reply_text(self, text, **kwargs):
            replies.append((text, kwargs))

    query = SimpleNamespace(
        message=FakeMessage(),
        data=callback,
        answer=AsyncMock(),
    )
    update = SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(id=7001),
    )
    context = SimpleNamespace(user_data={})

    await owner_handlers.owner_user_access_action_callback(update, context)

    assert context.user_data["owner_user_access_pending"] == expected_state
    assert replies and "Tap Cancel below or type cancel" in replies[0][0]
    query.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_non_owner_cannot_arm_owner_user_access_action(monkeypatch):
    from handlers import owner as owner_handlers

    monkeypatch.setattr(owner_handlers, "CONFIG", SimpleNamespace(owner_id=7001))
    query = SimpleNamespace(
        message=SimpleNamespace(chat=SimpleNamespace(type="private")),
        data="owner_user:ban",
        answer=AsyncMock(),
    )
    update = SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(id=7002),
    )
    context = SimpleNamespace(user_data={})

    await owner_handlers.owner_user_access_action_callback(update, context)

    assert "owner_user_access_pending" not in context.user_data
    query.answer.assert_awaited_once()
    assert query.answer.await_args.kwargs["show_alert"] is True


@pytest.mark.asyncio
async def test_owner_user_access_cancel_clears_pending_action(monkeypatch):
    from handlers import owner as owner_handlers

    monkeypatch.setattr(owner_handlers, "CONFIG", SimpleNamespace(owner_id=7001))
    message = SimpleNamespace(chat=SimpleNamespace(type="private"))
    query = SimpleNamespace(
        message=message,
        data="owner_user:cancel",
        answer=AsyncMock(),
        edit_message_text=AsyncMock(),
    )
    update = SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(id=7001),
    )
    context = SimpleNamespace(user_data={"owner_user_access_pending": "ban"})

    await owner_handlers.owner_user_access_cancel_callback(update, context)

    assert "owner_user_access_pending" not in context.user_data
    query.edit_message_text.assert_awaited_once()
