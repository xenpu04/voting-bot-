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
    assert any(sc("DAILY REWARDS").casefold() in label for label in labels)
    assert any(sc("MISSIONS").casefold() in label for label in labels)
    assert any(sc("EARN PREM CREDIT").casefold() in label for label in labels)
    assert any(sc("REQUEST").casefold() in label for label in labels)
    assert any(sc("WALLET").casefold() in label for label in labels)
    assert any(sc("GIVEAWAYS").casefold() in label for label in labels)

    owner_kb = keyboards.home_menu(is_owner=True)
    assert any(getattr(btn, "callback_data", None) == "owner_panel" for row in owner_kb.inline_keyboard for btn in row)

    banner_owner_kb = keyboards.welcome_banner_menu(is_owner=True)
    assert any(getattr(btn, "callback_data", None) == "owner_panel" for row in banner_owner_kb.inline_keyboard for btn in row)

    kb2 = keyboards.host_dashboard("giveaway_abc123456789")  # must not raise
    assert len(kb2.inline_keyboard) == 6



def test_home_menu_has_one_open_mini_app_entrypoint():
    from utils.small_caps import sc
    kb = keyboards.home_menu("https://example.com/creator")
    all_buttons = [button for row in kb.inline_keyboard for button in row]
    app_buttons = [button for button in all_buttons if getattr(button, "web_app", None)]

    assert len(app_buttons) == 1
    assert app_buttons[0].text in {sc("OPEN MINI APP"), sc("🚀 OPEN MINI APP")}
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
    open_buttons = [button for button in all_buttons if button.text.casefold().endswith(sc("OPEN MINI APP").casefold())]
    assert len(open_buttons) == 1
    assert open_buttons[0].callback_data == encode("community", "miniapp_unavailable")


def test_start_welcome_copy_uses_signature_typeface_and_correct_developer_link():
    from utils.formatting import home_menu_text
    from utils.small_caps import sc
    text = home_menu_text("Aarav")
    assert f"<b>{sc('ZEVIX VOTING')}</b>" in text
    assert f"{sc('YOUR GIVEAWAY SPACE')}" in text
    assert '<a href="https://t.me/ur_GOJodaddy">− 𝐀𝐑𝐓𝐇𝐔𝐑 ♛</a>' in text
    assert "Aarav" in text
    # The old sample copy must not be copied verbatim.
    assert "𝐖єʟᴄσϻє 𝐓σ 𝐏ʀєϻɪυϻ 𝐕σᴛє" not in text


def test_signature_typeface_preserves_markup_links_handles_and_commands():
    from utils.small_caps import sc
    raw = '<b>Welcome</b> @ur_GOJodaddy https://t.me/ur_GOJodaddy /start ID3F4'
    styled = sc(raw)
    assert "<b>" in styled and "</b>" in styled
    assert "@ur_GOJodaddy" in styled
    assert "https://t.me/ur_GOJodaddy" in styled
    assert "/start" in styled
    assert "ID3F4" in styled
    assert sc(styled) == styled



def test_font_argument_styles_positional_and_keyword_text():
    from utils.emoji_bot import _font_argument
    from utils.small_caps import sc

    args, kwargs = _font_argument(("123", "A welcome message"), {}, "text", 1)
    assert args == ("123", sc("A welcome message"))
    assert kwargs == {}

    args, kwargs = _font_argument((), {"text": "Another message"}, "text", 1)
    assert args == ()
    assert kwargs == {"text": sc("Another message")}


def test_font_argument_leaves_storage_records_unchanged():
    from utils.emoji_bot import _font_argument
    raw = "<b>STORAGE_RECORD</b>\nTYPE: CONFIG"
    args, kwargs = _font_argument(("123", raw), {}, "text", 1)
    assert args[1] == raw



def test_positional_html_text_is_keywordized_for_premium_emoji_upgrade():
    from utils.emoji_bot import _keywordize_text_argument

    args, kwargs = _keywordize_text_argument(("A welcome message",), {}, "text", 0)
    assert args == ()
    assert kwargs == {"text": "A welcome message"}

    args, kwargs = _keywordize_text_argument(("123", "A welcome message"), {}, "text", 1)
    assert args == ("123",)
    assert kwargs == {"text": "A welcome message"}

    # Keep following optional positional arguments in place; only typography
    # can be applied in-place for this less-common compatibility form.
    args, kwargs = _keywordize_text_argument(
        ("123", "A welcome message", "thread-id"), {}, "text", 1
    )
    assert args == ("123", "A welcome message", "thread-id")
    assert kwargs == {}



def test_home_menu_uses_configured_premium_emoji_icons(monkeypatch):
    from utils import premium_emoji

    monkeypatch.setattr(premium_emoji, "_icons_supported", True)
    monkeypatch.setattr(premium_emoji, "_premium_emojis_enabled", True)
    kb = keyboards.home_menu()
    from security.callbacks import encode
    buttons = [button for row in kb.inline_keyboard for button in row]
    giveaways = next(button for button in buttons if button.callback_data == encode("giveaways"))
    assert giveaways.to_dict().get("icon_custom_emoji_id") == premium_emoji.PREMIUM_EMOJI_IDS["🎁"]



def test_storage_record_bypasses_custom_emoji_conversion(monkeypatch):
    from utils import premium_emoji
    from utils.emoji_bot import _emojify_outgoing

    monkeypatch.setattr(premium_emoji, "_premium_emojis_enabled", True)
    raw = "<b>STORAGE_RECORD</b>\n{\"event\": \"✨ backup\"}"
    assert _emojify_outgoing(raw) == raw

    upgraded = _emojify_outgoing("<b>Welcome ✨</b>")
    assert f'<tg-emoji emoji-id="{premium_emoji.PREMIUM_EMOJI_IDS["✨"]}">✨</tg-emoji>' in upgraded



def test_premium_emoji_conversion_preserves_code_markup_and_urls(monkeypatch):
    from utils import premium_emoji

    monkeypatch.setattr(premium_emoji, "_premium_emojis_enabled", True)
    original = '<code>✨ keep plain</code> https://example.com/✨ and ✨ visible'
    upgraded = premium_emoji.emojify_html(original)
    assert "<code>✨ keep plain</code>" in upgraded
    assert "https://example.com/✨" in upgraded
    assert upgraded.endswith(
        f'<tg-emoji emoji-id="{premium_emoji.PREMIUM_EMOJI_IDS["✨"]}">✨</tg-emoji> visible'
    )
