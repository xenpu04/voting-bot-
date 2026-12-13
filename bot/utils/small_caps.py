"""
utils/small_caps.py

PREMIUM FONT LAYER. sc() keeps its name and signature so every existing
call site (buttons, labels, messages, headings) keeps working untouched,
but it now renders static text in Unicode SMALL CAPS: ᴀʙᴄᴅᴇꜰɢ ʜɪᴊᴋʟᴍɴ ...

These are real Unicode code points (not HTML/CSS), so they render the same
in every Telegram client. Anything that is not a plain A-Z / a-z letter —
digits, emoji, punctuation, Devanagari and other scripts — passes through
untouched. Bot commands (/plans), @mentions, URLs, HTML tags and HTML
entities (&amp;) are also left exactly as written so they keep working.

Still safe to call on static labels only; dynamic values (usernames,
ids, links) must never be passed through it.
"""
from __future__ import annotations

import re

_SMALL = {
    "a": "ᴀ", "b": "ʙ", "c": "ᴄ", "d": "ᴅ", "e": "ᴇ", "f": "ꜰ", "g": "ɢ",
    "h": "ʜ", "i": "ɪ", "j": "ᴊ", "k": "ᴋ", "l": "ʟ", "m": "ᴍ", "n": "ɴ",
    "o": "ᴏ", "p": "ᴘ", "q": "ǫ", "r": "ʀ", "s": "s", "t": "ᴛ", "u": "ᴜ",
    "v": "ᴠ", "w": "ᴡ", "x": "x", "y": "ʏ", "z": "ᴢ",
}

# Pieces that must NOT be restyled. Order matters (first match wins):
#   1. <pre>/<code> blocks and tg://user mention links (ids, codes, names
#      that must stay copyable / searchable / clickable as written)
#   2. <tg-emoji> spans, HTML tags and HTML entities
#   3. URLs, t.me / www links, e-mail / UPI-style handles, @mentions
#   4. /commands (only when they start a word)
#   5. mixed letter+digit tokens (ids / reference codes like PAY3F9A, GA12)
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
    return "".join(_SMALL.get(ch.lower(), ch) if ch.isascii() else ch for ch in chunk)


def sc(text: str) -> str:
    """Small-caps lettering for every piece of visible text (idempotent)."""
    if not text:
        return text
    out = []
    pos = 0
    for m in _KEEP.finditer(text):
        out.append(_style(text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_style(text[pos:]))
    return "".join(out)


def display(text: str) -> str:
    """Screen-title lettering — same small-caps face as everything else."""
    return sc(text)
