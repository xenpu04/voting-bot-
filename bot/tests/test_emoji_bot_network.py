from __future__ import annotations

import pytest
from telegram.error import NetworkError, BadRequest
from telegram.ext import ExtBot

from utils.emoji_bot import PremiumEmojiBot


@pytest.mark.asyncio
async def test_callback_ack_retries_once_after_transient_network_error(monkeypatch):
    attempts = []
    delays = []

    async def fake_answer(self, *args, **kwargs):
        attempts.append((args, kwargs))
        if len(attempts) == 1:
            raise NetworkError("temporary connection failure")
        return True

    async def fake_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(ExtBot, "answer_callback_query", fake_answer)
    monkeypatch.setattr("utils.emoji_bot.asyncio.sleep", fake_sleep)
    bot = PremiumEmojiBot(token="123456:TEST-TOKEN-not-real")

    result = await bot.answer_callback_query("callback-1", text="Checking")

    assert result is True
    assert len(attempts) == 2
    assert delays == [0.15]


@pytest.mark.asyncio
async def test_callback_ack_stops_after_three_network_failures(monkeypatch):
    attempts = []
    delays = []

    async def fake_answer(self, *args, **kwargs):
        attempts.append((args, kwargs))
        raise NetworkError("temporary connection failure")

    async def fake_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(ExtBot, "answer_callback_query", fake_answer)
    monkeypatch.setattr("utils.emoji_bot.asyncio.sleep", fake_sleep)
    bot = PremiumEmojiBot(token="123456:TEST-TOKEN-not-real")

    result = await bot.answer_callback_query("callback-2")

    assert result is False
    assert len(attempts) == 3
    assert delays == [0.15, 0.30]


@pytest.mark.asyncio
async def test_callback_ack_preserves_non_network_bad_request(monkeypatch):
    async def fake_answer(self, *args, **kwargs):
        raise BadRequest("bad callback query")

    monkeypatch.setattr(ExtBot, "answer_callback_query", fake_answer)
    bot = PremiumEmojiBot(token="123456:TEST-TOKEN-not-real")

    with pytest.raises(BadRequest):
        await bot.answer_callback_query("callback-3")
