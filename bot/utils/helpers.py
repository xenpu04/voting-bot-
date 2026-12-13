"""Shared helper functions for handler state management."""
from __future__ import annotations

USER_FACING_ERROR = "Something went wrong while processing this request. Please try again."


def clear_awaiting_states(user_data: dict) -> None:
    """Clear every one-shot text/photo input state before a new flow begins."""
    for key in (
        "awaiting_name_for", "awaiting_channel_input", "awaiting_vote_amount",
        "awaiting_disqualify_id", "awaiting_user_vote_lookup",
        "awaiting_banner_photo", "awaiting_payment_qr_photo",
        "awaiting_payment_reference_for", "awaiting_photo_for",
        "gw_pending_create", "gw_pending_host_channel_id",
    ):
        user_data.pop(key, None)
