"""
utils/small_caps.py

ZEVIX SIGNATURE TYPOGRAPHY.

sc() is the single shared text-style layer used by outgoing bot messages,
captions, callback toasts and keyboard labels. It combines bold-serif
uppercase glyphs with the distinctive Greek/Cyrillic/small-cap lowercase
forms used in the requested ZEVIX wordmark. It is Unicode text, not a
Telegram client font setting, so it is displayed consistently as text.

HTML tags/entities, commands, handles, URLs, code blocks and mixed
letter/digit identifiers are preserved. Non-Latin scripts, punctuation
and emoji pass through unchanged. Calling sc() more than once is safe.
"""
from __future__ import annotations

import re

_BOLD_UPPER_START = 0x1D400
_BOLD_DIGIT_START = 0x1D7CE

_LOWER = {
    "a": "α", "b": "ʙ", "c": "ᴄ", "d": "ᴅ", "e": "є", "f": "ғ",
    "g": "ɢ", "h": "н", "i": "ɪ", "j": "ᴊ", "k": "ᴋ", "l": "ʟ",
    "m": "ϻ", "n": "η", "o": "σ", "p": "ᴘ", "q": "ǫ", "r": "ʀ",
    "s": "ѕ", "t": "ᴛ", "u": "υ", "v": "ν", "w": "ω", "x": "х",
    "y": "у", "z": "ᴢ",
}

# Text that must remain byte-for-byte unchanged:
# 1. pre/code content and Telegram user-mention links
# 2. emoji spans, HTML tags and entities
# 3. URLs, t.me links, email addresses and @handles
# 4. bot commands
# 5. mixed alphanumeric IDs/codes (e.g. PAY3F9A, GA12)
_KEEP = re.compile(
    r"(<(pre|code)\b[^>]*>.*?</\2>"
    r"|<a\s+[^>]*href=[\"']tg://[^>]*>.*?</a>"
    r"|<tg-emoji[^>]*>.*?</tg-emoji>"
    r"|</?[A-Za-z][^>]*>"
    r"|&#?\w+;"
    r"|https?://\S+"
    r"|\b(?:t\.me|telegram\.me|www\.)\S*"
    r"|[\w.\-+]+@[\w.\-]+"
    r"|@\w+"
    r"|(?<!\S)/[A-Za-z_]+"
    r"|\b(?=\w*\d)(?=\w*[A-Za-z])\w+\b)",
    re.DOTALL,
)


def _style(chunk: str) -> str:
    out: list[str] = []
    for char in chunk:
        if "A" <= char <= "Z":
            out.append(chr(_BOLD_UPPER_START + ord(char) - ord("A")))
        elif "a" <= char <= "z":
            out.append(_LOWER[char])
        elif "0" <= char <= "9":
            out.append(chr(_BOLD_DIGIT_START + ord(char) - ord("0")))
        else:
            out.append(char)
    return "".join(out)


def sc(text: str) -> str:
    """Render visible prose in the ZEVIX signature typeface, preserving markup."""
    if not text:
        return text
    out: list[str] = []
    pos = 0
    for match in _KEEP.finditer(text):
        out.append(_style(text[pos:match.start()]))
        out.append(match.group(0))
        pos = match.end()
    out.append(_style(text[pos:]))
    return "".join(out)


def display(text: str) -> str:
    """Screen-title lettering; deliberately identical to the shared style."""
    return sc(text)
