"""utils/helpers.py — small shared utilities."""
from __future__ import annotations


def safe_int(raw: str, default: int = 0) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def chunk(seq: list, size: int):
    for i in range(0, len(seq), size):
        yield seq[i : i + size]


USER_FACING_ERROR = "⚠️ Something went wrong. Please try again."

# Every "awaiting a free-text/photo reply" flag the bot ever sets on
# context.user_data. Single source of truth — text_router/photo_router in
# main.py check these same names, and clear_awaiting_states() below clears
# every one of them.
#
# BUG FIX (state leak between flows): each of these used to be set
# in isolation, with nothing clearing any OTHER pending flag first. If a
# host abandoned one flow half-way (e.g. tapped Create with zero channels,
# which sets awaiting_channel_input, then never actually sent a channel)
# and later started a completely different flow (e.g. opened a giveaway
# link, which sets awaiting_name_for), BOTH flags stayed true at once.
# text_router checks flags in a fixed priority order, so the stale
# awaiting_channel_input flag silently hijacked every future text message
# — including the participant's display-name reply — into the Add
# Channel flow instead. Every place that starts one of these flows now
# calls clear_awaiting_states() first, so only ever one is active per
# user at a time.
AWAITING_STATE_KEYS = (
    "awaiting_channel_input",
    "awaiting_giveaway_host_channel_input",
    "awaiting_payment_reference_for",
    "awaiting_vote_amount",
    "awaiting_name_for",
    "awaiting_photo_for",
    "awaiting_banner_photo",
    "awaiting_payment_qr_photo",
    "awaiting_disqualify_id",
    "awaiting_user_vote_lookup",
    "awaiting_complaint",
    "gw_pending_create",
    "gw_pending_host_channel_id",
)


def clear_awaiting_states(user_data: dict) -> None:
    """Clears every known 'awaiting free-text/photo reply' flag. Call this
    BEFORE setting a new one, so starting any flow always cancels
    whatever flow the user may have left hanging — never two states
    active for the same user at once."""
    for key in AWAITING_STATE_KEYS:
        user_data.pop(key, None)
