"""Optional Telegram custom emoji support with safe Unicode fallback."""
from __future__ import annotations

PREMIUM_EMOJI_IDS: dict[str, str] = {}
_icons_supported = True


def set_icons_supported(supported: bool) -> None:
    global _icons_supported
    _icons_supported = bool(supported)


def icons_supported() -> bool:
    return _icons_supported


def premium_emoji_id(name: str) -> str | None:
    return PREMIUM_EMOJI_IDS.get(name) if _icons_supported else None
