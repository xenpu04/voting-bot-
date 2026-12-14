from __future__ import annotations

from types import SimpleNamespace

import pytest
from handlers import start as start_handlers


class FakeMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, parse_mode=None):
        self.replies.append((text, parse_mode))


class FakeUpdate:
    def __init__(self, user_id, chat_type="private"):
        self.effective_user = SimpleNamespace(id=user_id)
        self.effective_chat = SimpleNamespace(type=chat_type)
        self.effective_message = FakeMessage()


@pytest.mark.asyncio
async def test_ownercheck_reports_match_without_exposing_configured_owner_id(monkeypatch):
    monkeypatch.setattr(start_handlers, "CONFIG", SimpleNamespace(owner_id=123456))
    update = FakeUpdate(123456)

    await start_handlers.ownercheck_cmd(update, SimpleNamespace())

    text, parse_mode = update.effective_message.replies[0]
    assert "OWNER ID MATCHED" in text
    assert "<code>123456</code>" in text
    assert parse_mode == "HTML"


@pytest.mark.asyncio
async def test_ownercheck_reports_mismatch_and_shows_only_callers_id(monkeypatch):
    monkeypatch.setattr(start_handlers, "CONFIG", SimpleNamespace(owner_id=111111))
    update = FakeUpdate(222222)

    await start_handlers.ownercheck_cmd(update, SimpleNamespace())

    text, parse_mode = update.effective_message.replies[0]
    assert "OWNER ID DOES NOT MATCH" in text
    assert "<code>222222</code>" in text
    assert "111111" not in text
    assert "redeploy" in text.lower()


@pytest.mark.asyncio
async def test_ownercheck_requires_private_chat(monkeypatch):
    monkeypatch.setattr(start_handlers, "CONFIG", SimpleNamespace(owner_id=123456))
    update = FakeUpdate(123456, chat_type="group")

    await start_handlers.ownercheck_cmd(update, SimpleNamespace())

    text, _ = update.effective_message.replies[0]
    assert "private chat" in text.lower()
