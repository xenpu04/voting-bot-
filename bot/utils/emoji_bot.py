"""
utils/emoji_bot.py

Single choke point that makes premium custom emoji work in message
TEXT (bodies and captions) — the text-side counterpart to
utils/keyboards.py, which is already the single choke point that makes
them work on BUTTONS via icon_id_for().

Without this, fixing the "premium emoji not working in the text area"
bug would mean editing ~40+ call sites across handlers/*.py and
services/*.py that each interpolate a plain emoji straight into a
string (see utils/premium_emoji.py's emojify_html() docstring for why).
Instead, this Bot subclass intercepts every outgoing send_message /
edit_message_text / send_photo / edit_message_caption / send_document
call and swaps in <tg-emoji> tags — but ONLY when that specific call is
using parse_mode="HTML" (the same condition utils/premium_emoji.tg_emoji()
already requires). Plain-text calls are left completely untouched,
since injecting an HTML tag there would show the literal tag to the
user instead of rendering as an emoji.

HOW THIS GETS WIRED IN
-----------------------
main.py swaps the class of the ExtBot instance ApplicationBuilder
already constructs (`app.bot.__class__ = PremiumEmojiBot`) right after
`.build()`. That's enough — PremiumEmojiBot adds no new attributes or
different __init__, it only overrides the methods below — so every
`update.message.reply_text(...)`, `query.edit_message_text(...)`,
`context.bot.send_message(...)`, etc. across the whole app automatically
routes through the same already-constructed bot instance and picks up
these overrides, with zero changes needed anywhere else.

ENTITY-ERROR FALLBACK (self-heals the class of bug that crashed the
giveaway wizard: a mapped emoji, e.g. a plain "→" arrow, that Telegram's
<tg-emoji> tag refuses as content, raising BadRequest: Entity_text_invalid)
---------------------------------------------------------------------------
utils/keyboards.py already has a global kill-switch for BUTTON icons
(icons_supported()/set_icons_supported() in utils/premium_emoji.py,
tripped by the startup probe and the global error handler in main.py) —
if Telegram rejects icon_custom_emoji_id, every button anywhere in the
app quietly stops attempting icons. TEXT tags had no equivalent: one bad
entry in PREMIUM_EMOJI_IDS meant every message containing it failed to
send at all, with no fallback. _call_emojified() below closes that gap:
if the emoji-upgraded text/caption is what Telegram rejects, it retries
once with the original, un-upgraded text — so a bad id degrades that one
message to plain emoji instead of failing the send outright.
"""
from __future__ import annotations
import asyncio
import logging
from telegram.ext import ExtBot
from telegram.error import BadRequest, NetworkError

from utils.premium_emoji import emojify_html, premium_emojis_enabled
from utils.small_caps import sc
from services.outgoing_content_filter import sanitize_outgoing_text

logger = logging.getLogger("emoji_bot")

# Configured by main.post_init after the local policy rules are loaded.
_STORAGE_PREFIX = "<b>STORAGE_RECORD</b>"


def set_outbound_name_filter(name_filter) -> None:
    from services.outgoing_content_filter import configure_outgoing_name_filter
    configure_outgoing_name_filter(name_filter)


def _guard_outgoing(value):
    sanitized = sanitize_outgoing_text(value)
    if sanitized != value:
        logger.warning("Suppressed an outgoing Telegram message containing a prohibited phrase.")
    return sanitized


def _guard_argument(args, kwargs, key: str, positional_index: int):
    """Sanitize text/caption whether the caller passed it by name or position."""
    safe_args = list(args)
    safe_kwargs = dict(kwargs)
    if key in safe_kwargs:
        safe_kwargs[key] = _guard_outgoing(safe_kwargs[key])
    elif len(safe_args) > positional_index:
        safe_args[positional_index] = _guard_outgoing(safe_args[positional_index])
    return tuple(safe_args), safe_kwargs


def _is_html(parse_mode) -> bool:
    return parse_mode == "HTML" or (
        parse_mode is not None and getattr(parse_mode, "value", None) == "HTML"
    )


def _emojify_outgoing(text):
    """Upgrade user-visible HTML emoji, never machine-readable storage records."""
    if not isinstance(text, str) or text.startswith(_STORAGE_PREFIX):
        return text
    return emojify_html(text)


def _is_entity_error(exc: BadRequest) -> bool:
    """True for a BadRequest caused by a malformed/invalid message entity —
    e.g. "Entity_text_invalid" (the bug that crashed the giveaway wizard:
    an emoji mapped in PREMIUM_EMOJI_IDS that Telegram's <tg-emoji> tag
    won't accept as content) or a bad/expired custom_emoji_id. Deliberately
    narrow (only matches entity/emoji-parsing wording) so it never masks
    an unrelated BadRequest, e.g. a bad chat_id or a blocked user."""
    msg = str(exc).lower()
    return "entity" in msg or "custom_emoji" in msg or "custom emoji" in msg


def _font(text):
    """Apply the ZEVIX signature typeface to visible text/captions, except
    storage-channel records (machine-read JSON/headers that stay byte-exact)."""
    if not isinstance(text, str) or text.startswith(_STORAGE_PREFIX):
        return text
    return sc(text)


def _font_argument(args, kwargs, key: str, positional_index: int):
    """Apply the shared typeface for either keyword- or positional-text calls."""
    safe_args = list(args)
    safe_kwargs = dict(kwargs)
    if key in safe_kwargs:
        safe_kwargs[key] = _font(safe_kwargs[key])
    elif len(safe_args) > positional_index:
        safe_args[positional_index] = _font(safe_args[positional_index])
    return tuple(safe_args), safe_kwargs


def _keywordize_text_argument(args, kwargs, key: str, positional_index: int):
    """Move a final positional text argument to its keyword so HTML emoji
    enhancement works for safe_edit() and other positional call sites.
    Only do this when no optional positional arguments follow it."""
    safe_args = list(args)
    safe_kwargs = dict(kwargs)
    if key not in safe_kwargs and len(safe_args) == positional_index + 1:
        safe_kwargs[key] = safe_args.pop(positional_index)
    return tuple(safe_args), safe_kwargs


class PremiumEmojiBot(ExtBot):
    """Drop-in ExtBot replacement — see module docstring."""

    # ExtBot (and its whole base chain: Bot, TelegramObject) declares
    # __slots__ for every attribute — it has no __dict__. A subclass that
    # doesn't also declare __slots__ = () implicitly gets a __dict__ added,
    # which changes the instance memory layout. `app.bot.__class__ = ...`
    # requires the old and new class to have identical layout, so without
    # this line the reassignment in main.py raises:
    #   TypeError: __class__ assignment: 'PremiumEmojiBot' object layout
    #   differs from 'ExtBot'
    # This class adds no new instance attributes, so an empty slots tuple
    # is correct and keeps the layout identical to ExtBot.
    __slots__ = ()

    @staticmethod
    async def _call_emojified(bound_super_method, kwargs: dict, args: tuple, key: str, original: str):
        """Await bound_super_method(*args, **kwargs), where kwargs[key] has
        already been upgraded to include <tg-emoji> tags. On an entity-
        related BadRequest, retry once with kwargs[key] reset to the
        original plain-emoji text instead of letting the send fail."""
        try:
            return await bound_super_method(*args, **kwargs)
        except BadRequest as e:
            if kwargs.get(key) != original and _is_entity_error(e):
                logger.warning(
                    "Emoji-upgraded %s rejected by Telegram (%s) — "
                    "retrying with plain emoji instead of failing the send.",
                    key, e,
                )
                kwargs[key] = original
                return await bound_super_method(*args, **kwargs)
            raise

    async def send_message(self, *args, **kwargs):
        args, kwargs = _guard_argument(args, kwargs, "text", 1)
        args, kwargs = _keywordize_text_argument(args, kwargs, "text", 1)
        if premium_emojis_enabled() and "text" in kwargs and _is_html(kwargs.get("parse_mode")):
            original = kwargs["text"] = _font(kwargs["text"])
            kwargs["text"] = _emojify_outgoing(original)
            return await self._call_emojified(super().send_message, kwargs, args, "text", original)
        args, kwargs = _font_argument(args, kwargs, "text", 1)
        return await super().send_message(*args, **kwargs)

    async def edit_message_text(self, *args, **kwargs):
        args, kwargs = _guard_argument(args, kwargs, "text", 0)
        args, kwargs = _keywordize_text_argument(args, kwargs, "text", 0)
        if premium_emojis_enabled() and "text" in kwargs and _is_html(kwargs.get("parse_mode")):
            original = kwargs["text"] = _font(kwargs["text"])
            kwargs["text"] = _emojify_outgoing(original)
            return await self._call_emojified(super().edit_message_text, kwargs, args, "text", original)
        args, kwargs = _font_argument(args, kwargs, "text", 0)
        return await super().edit_message_text(*args, **kwargs)

    async def send_photo(self, *args, **kwargs):
        args, kwargs = _guard_argument(args, kwargs, "caption", 2)
        args, kwargs = _keywordize_text_argument(args, kwargs, "caption", 2)
        if premium_emojis_enabled() and "caption" in kwargs and _is_html(
            kwargs.get("parse_mode") or kwargs.get("caption_parse_mode")
        ):
            original = kwargs["caption"] = _font(kwargs["caption"])
            kwargs["caption"] = _emojify_outgoing(original)
            return await self._call_emojified(super().send_photo, kwargs, args, "caption", original)
        args, kwargs = _font_argument(args, kwargs, "caption", 2)
        return await super().send_photo(*args, **kwargs)

    async def edit_message_caption(self, *args, **kwargs):
        args, kwargs = _guard_argument(args, kwargs, "caption", 0)
        args, kwargs = _keywordize_text_argument(args, kwargs, "caption", 0)
        if premium_emojis_enabled() and "caption" in kwargs and _is_html(
            kwargs.get("parse_mode") or kwargs.get("caption_parse_mode")
        ):
            original = kwargs["caption"] = _font(kwargs["caption"])
            kwargs["caption"] = _emojify_outgoing(original)
            return await self._call_emojified(super().edit_message_caption, kwargs, args, "caption", original)
        args, kwargs = _font_argument(args, kwargs, "caption", 0)
        return await super().edit_message_caption(*args, **kwargs)

    async def send_document(self, *args, **kwargs):
        args, kwargs = _guard_argument(args, kwargs, "caption", 2)
        args, kwargs = _keywordize_text_argument(args, kwargs, "caption", 2)
        if premium_emojis_enabled() and "caption" in kwargs and _is_html(
            kwargs.get("parse_mode") or kwargs.get("caption_parse_mode")
        ):
            original = kwargs["caption"] = _font(kwargs["caption"])
            kwargs["caption"] = _emojify_outgoing(original)
            return await self._call_emojified(super().send_document, kwargs, args, "caption", original)
        args, kwargs = _font_argument(args, kwargs, "caption", 2)
        return await super().send_document(*args, **kwargs)

    async def answer_callback_query(self, *args, **kwargs):
        # Callback acknowledgements are short-lived UI feedback, not the vote
        # itself. A transient connect failure must not abort the handler before
        # it reaches the actual business logic. Retry ONLY this idempotent-ish
        # acknowledgement; never replay send_message or vote writes here.
        args, kwargs = _guard_argument(args, kwargs, "text", 1)
        args, kwargs = _keywordize_text_argument(args, kwargs, "text", 1)
        args, kwargs = _font_argument(args, kwargs, "text", 1)

        for attempt in range(3):
            try:
                return await super().answer_callback_query(*args, **kwargs)
            except NetworkError as exc:
                if attempt == 2:
                    logger.warning(
                        "Telegram callback acknowledgement unavailable after bounded retries (%s).",
                        type(exc).__name__,
                    )
                    return False
                await asyncio.sleep(0.15 * (2 ** attempt))
            except BadRequest:
                # If the first request reached Telegram but its response was
                # lost, a retry can legitimately report that the callback
                # query has already expired/been answered. The acknowledgement
                # is optional; do not turn that into a failed user operation.
                if attempt > 0:
                    logger.debug("Callback acknowledgement expired after a network retry.")
                    return False
                raise

    async def send_video(self, *args, **kwargs):
        args, kwargs = _guard_argument(args, kwargs, "caption", 6)
        args, kwargs = _font_argument(args, kwargs, "caption", 6)
        return await super().send_video(*args, **kwargs)

    async def send_animation(self, *args, **kwargs):
        args, kwargs = _guard_argument(args, kwargs, "caption", 6)
        args, kwargs = _font_argument(args, kwargs, "caption", 6)
        return await super().send_animation(*args, **kwargs)

    async def send_audio(self, *args, **kwargs):
        args, kwargs = _guard_argument(args, kwargs, "caption", 5)
        args, kwargs = _font_argument(args, kwargs, "caption", 5)
        return await super().send_audio(*args, **kwargs)

    async def send_voice(self, *args, **kwargs):
        args, kwargs = _guard_argument(args, kwargs, "caption", 2)
        args, kwargs = _font_argument(args, kwargs, "caption", 2)
        return await super().send_voice(*args, **kwargs)

