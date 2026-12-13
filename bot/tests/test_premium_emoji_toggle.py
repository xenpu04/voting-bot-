from __future__ import annotations

import pytest

from services.bot_settings import BotSettingsService
from utils import premium_emoji
from utils.keyboards import _btn


@pytest.fixture(autouse=True)
def restore_premium_emoji_flag():
    premium_emoji.set_premium_emojis_enabled(True)
    premium_emoji.set_icons_supported(True)
    yield
    premium_emoji.set_premium_emojis_enabled(True)
    premium_emoji.set_icons_supported(True)


def test_off_keeps_plain_unicode_emoji_in_messages_and_buttons():
    premium_emoji.set_premium_emojis_enabled(False)
    plain = "Welcome 🎁"
    assert premium_emoji.emojify_html(plain) == plain
    assert premium_emoji.tg_emoji("🎁") == "🎁"
    assert premium_emoji.icon_id_for("🎁 Create") is None
    button = _btn("🎁 Create", "create")
    assert button.text.startswith("🎁")


def test_on_uses_configured_custom_emoji_ids():
    premium_emoji.set_premium_emojis_enabled(True)
    assert "<tg-emoji" in premium_emoji.emojify_html("Welcome 🎁")
    assert "<tg-emoji" in premium_emoji.tg_emoji("🎁")
    assert premium_emoji.icon_id_for("🎁 Create") is not None


@pytest.mark.asyncio
async def test_premium_emoji_setting_persists_across_service_reload(records):
    settings = BotSettingsService(records)
    assert await settings.load() is True  # preserves historical default
    await settings.set_premium_emoji_enabled(False)
    assert premium_emoji.premium_emojis_enabled() is False

    restarted_settings = BotSettingsService(records)
    assert await restarted_settings.load() is False
    assert premium_emoji.premium_emojis_enabled() is False

    await restarted_settings.set_premium_emoji_enabled(True)
    assert premium_emoji.premium_emojis_enabled() is True
