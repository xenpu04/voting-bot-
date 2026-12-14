from __future__ import annotations

import pytest

from storage.recovery import ActiveGiveawayRestoreRequired, ensure_active_giveaway_restore


def test_restore_guard_is_ignored_for_fresh_test_bot_when_disabled():
    ensure_active_giveaway_restore([], required=False)


def test_restore_guard_blocks_an_empty_active_giveaway_restore():
    with pytest.raises(ActiveGiveawayRestoreRequired, match="no active giveaway"):
        ensure_active_giveaway_restore([], required=True)


def test_restore_guard_allows_a_verified_active_giveaway_restore():
    ensure_active_giveaway_restore([object()], required=True)


def test_restore_guard_blocks_when_recovered_active_count_does_not_match_expected():
    with pytest.raises(ActiveGiveawayRestoreRequired, match="Expected 4 active"):
        ensure_active_giveaway_restore([object(), object(), object()], required=True, expected_count=4)


def test_restore_guard_allows_exact_expected_active_count():
    ensure_active_giveaway_restore([object(), object()], required=True, expected_count=2)
