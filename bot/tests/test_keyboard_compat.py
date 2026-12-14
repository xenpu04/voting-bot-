"""
tests/test_keyboard_compat.py
Proves the app doesn't hard-crash if deployed against an older
python-telegram-bot that predates the `style` field (added in 22.7 for
Bot API 9.4). This exact scenario — a stale/cached dependency install —
is a realistic real-world failure mode, not a hypothetical: every single
keyboard in the app uses `style`, so without a fallback, an old library
would break literally every button, including /start's home menu.
"""
from __future__ import annotations
from utils import keyboards


class OldInlineKeyboardButton:
    """Simulates python-telegram-bot < 22.7: no `style` kwarg accepted."""
    def __init__(self, text, callback_data=None, url=None):
        if callback_data is not None:
            self.callback_data = callback_data
        if url is not None:
            self.url = url
        self.text = text

    def __repr__(self):
        return f"OldButton({self.text!r})"


def test_btn_falls_back_when_style_unsupported(monkeypatch):
    monkeypatch.setattr(keyboards, "InlineKeyboardButton", OldInlineKeyboardButton)
    btn = keyboards._btn("Vote", "vote:g1:p1", style="success")
    assert btn.callback_data == "vote:g1:p1"
    assert not hasattr(btn, "style")  # never crashed, just degraded


def test_btn_uses_style_when_supported():
    # Sanity check the normal (current, real) path still applies style
    btn = keyboards._btn("Vote", "vote:g1:p1", style="success")
    assert btn.to_dict().get("style") == "success"


def test_url_btn_falls_back_when_style_unsupported(monkeypatch):
    monkeypatch.setattr(keyboards, "InlineKeyboardButton", OldInlineKeyboardButton)
    btn = keyboards._url_btn("Open", "https://example.com", style="primary")
    assert btn.url == "https://example.com"
    assert not hasattr(btn, "style")


def test_full_keyboard_builds_without_crashing_on_old_library(monkeypatch):
    """The actual scenario from the bug report: does /start's home_menu()
    survive an old-library environment instead of throwing?"""
    monkeypatch.setattr(keyboards, "InlineKeyboardButton", OldInlineKeyboardButton)
    kb = keyboards.home_menu()  # must not raise
    assert len(kb.inline_keyboard) >= 8
    callbacks = [getattr(btn, "callback_data", None) for row in kb.inline_keyboard for btn in row]
    labels = [btn.text.casefold() for row in kb.inline_keyboard for btn in row]
    assert "owner_panel" not in callbacks
    from utils.small_caps import sc
    assert any(sc("daily rewards").casefold() in label for label in labels)
    assert any(sc("missions").casefold() in label for label in labels)
    assert any(sc("earn prem credit").casefold() in label for label in labels)
    assert any(sc("request").casefold() in label for label in labels)
    assert any(sc("wallet").casefold() in label for label in labels)
    assert any(sc("giveaways").casefold() in label for label in labels)

    owner_kb = keyboards.home_menu(is_owner=True)
    assert any(getattr(btn, "callback_data", None) == "owner_panel" for row in owner_kb.inline_keyboard for btn in row)

    banner_owner_kb = keyboards.welcome_banner_menu(is_owner=True)
    assert any(getattr(btn, "callback_data", None) == "owner_panel" for row in banner_owner_kb.inline_keyboard for btn in row)

    kb2 = keyboards.host_dashboard("giveaway_abc123456789")  # must not raise
    assert len(kb2.inline_keyboard) == 6



def test_home_menu_has_one_open_mini_app_entrypoint():
    from utils.premium_style import premium_font
    kb = keyboards.home_menu("https://example.com/creator")
    all_buttons = [button for row in kb.inline_keyboard for button in row]
    app_buttons = [button for button in all_buttons if getattr(button, "web_app", None)]

    assert len(app_buttons) == 1
    assert app_buttons[0].text == premium_font("OPEN MINI APP")
    assert app_buttons[0].web_app.url == "https://example.com/creator"
    labels = [button.text.casefold() for button in all_buttons]
    assert not any(
        any(label in text for text in labels)
        for label in ("creator studio", "promo code", "my history", "events", "features")
    )


def test_home_menu_without_webapp_has_one_safe_fallback_button():
    from security.callbacks import encode
    kb = keyboards.home_menu()
    all_buttons = [button for row in kb.inline_keyboard for button in row]
    from utils.small_caps import sc
    open_buttons = [button for button in all_buttons if sc("open mini app").casefold() == button.text.casefold()]
    assert len(open_buttons) == 1
    assert open_buttons[0].callback_data == encode("community", "miniapp_unavailable")


def test_start_welcome_copy_uses_premium_typography_and_creator_credit():
    from utils.formatting import home_menu_text
    text = home_menu_text("Aarav")
    assert "𝐖єʟᴄσϻє 𝐓σ 𝐏ʀєϻɪυϻ 𝐕σᴛє" in text
    assert "𝐘συʀ 𝐒ϻαʀᴛ 𝐕σᴛɪηɢ 𝐏ʟαᴛғσʀϻ" in text
    assert '<a href="https://t.me/FLEXSAMAY">𝐒αм𝐀у</a>' in text
    assert "Aarav" in text
