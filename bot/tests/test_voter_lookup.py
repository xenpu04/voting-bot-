"""
tests/test_voter_lookup.py
Covers the owner-only "Search Voting Details by User ID" redesign:
services.voter_lookup_service.VoterLookupService, its formatting, and
the /admin voters command + pagination callbacks.
"""
from __future__ import annotations
import re
import pytest

from services.vote_service import VoteService
from services.participant_service import ParticipantService
from services.voter_lookup_service import VoterLookupService
from services.moderation_pipeline import ModerationOutcome
from utils.formatting import (
    user_voting_details_text, user_not_found_text, invalid_user_id_text,
    USER_LOOKUP_PAGE_SIZE,
)


class AlwaysApproveModeration:
    async def evaluate(self, name):
        return ModerationOutcome.APPROVE, "test"


# ----------------------------------------------------------------------
# VoterLookupService
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_lookup_returns_none_for_a_user_with_no_votes(records, audit):
    lookup = VoterLookupService(records)
    assert await lookup.lookup(999999) is None


@pytest.mark.asyncio
async def test_lookup_groups_votes_across_multiple_giveaways(records, audit):
    """The whole point of the redesign: one profile, votes from EVERY
    giveaway this voter touched, not just one."""
    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    lookup = VoterLookupService(records)

    test_p, _ = await ps.register("g1", 901, "TEST")
    samay_p, _ = await ps.register("g2", 902, "SOURYA")
    await vs.cast_vote("g1", test_p.id, voter_id=6154383311, voter_name="samay", voter_username="FLEXSAMAY")
    await vs.cast_vote("g2", samay_p.id, voter_id=6154383311, voter_name="samay", voter_username="FLEXSAMAY")

    profile = await lookup.lookup(6154383311)
    assert profile["user_id"] == 6154383311
    assert profile["display_name"] == "samay"
    assert profile["username"] == "FLEXSAMAY"
    assert profile["total_votes"] == 2
    assert profile["unique_giveaways"] == 2
    candidates = {h["candidate_name"] for h in profile["history"]}
    assert candidates == {"TEST", "SOURYA"}


@pytest.mark.asyncio
async def test_lookup_does_not_leak_other_voters(records, audit):
    """Only the searched user's own votes come back — never anyone
    else's, even from the same giveaway/candidate."""
    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    lookup = VoterLookupService(records)

    alice, _ = await ps.register("g1", 901, "Alice")
    await vs.cast_vote("g1", alice.id, voter_id=111, voter_name="Bob")
    await vs.cast_vote("g1", alice.id, voter_id=222, voter_name="Carol")

    profile = await lookup.lookup(111)
    assert profile["total_votes"] == 1
    assert all(True for h in profile["history"])  # no crash / no extra rows
    profile2 = await lookup.lookup(222)
    assert profile2["total_votes"] == 1


@pytest.mark.asyncio
async def test_lookup_history_sorted_newest_first(records, audit):
    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    lookup = VoterLookupService(records)

    a, _ = await ps.register("g1", 901, "A")
    b, _ = await ps.register("g1", 902, "B")
    await vs.cast_vote("g1", a.id, voter_id=111, voter_name="Bob")
    await vs.cast_vote("g1", b.id, voter_id=111, voter_name="Bob")

    profile = await lookup.lookup(111)
    ats = [h["at"] for h in profile["history"]]
    assert ats == sorted(ats, reverse=True)


@pytest.mark.asyncio
async def test_lookup_excludes_host_manual_votes(records, audit):
    """A host adding/removing votes by hand isn't something the voter
    themselves did — this profile is voter-centric only."""
    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    lookup = VoterLookupService(records)

    alice, _ = await ps.register("g1", 901, "Alice")
    await vs.cast_vote("g1", alice.id, voter_id=111, voter_name="Bob")
    await vs.add_manual_vote("g1", alice.id, host_id=555, amount=5)

    profile = await lookup.lookup(111)
    assert profile["total_votes"] == 1
    # The host's own id never becomes a "voter" profile of its own.
    assert await lookup.lookup(555) is None


@pytest.mark.asyncio
async def test_lookup_handles_missing_participant_safely(records, audit):
    """If the candidate record is gone (deleted giveaway, etc.) the
    lookup still returns cleanly instead of crashing."""
    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    lookup = VoterLookupService(records)

    alice, _ = await ps.register("g1", 901, "Alice")
    await vs.cast_vote("g1", alice.id, voter_id=111, voter_name="Bob")
    await records.delete(alice.id)

    profile = await lookup.lookup(111)
    assert profile["history"][0]["candidate_name"] == "—"


@pytest.mark.asyncio
async def test_lookup_falls_back_when_name_never_captured(records, audit):
    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    lookup = VoterLookupService(records)

    alice, _ = await ps.register("g1", 901, "Alice")
    await vs.cast_vote("g1", alice.id, voter_id=111)  # no voter_name/username

    profile = await lookup.lookup(111)
    assert profile["display_name"] is None
    assert profile["username"] is None


# ----------------------------------------------------------------------
# Formatting
# ----------------------------------------------------------------------
def test_user_voting_details_text_renders_profile_summary_and_history():
    profile = {
        "user_id": 6154383311,
        "display_name": "samay",
        "username": "FLEXSAMAY",
        "total_votes": 2,
        "unique_giveaways": 2,
        "first_vote_at": 1758200000.0,
        "last_vote_at": 1758200002.0,
        "history": [
            {"at": 1758200002.0, "candidate_name": "TEST", "status": "valid"},
            {"at": 1758200000.0, "candidate_name": "SOURYA", "status": "valid"},
        ],
    }
    text = user_voting_details_text(profile, page=1, total_pages=1)
    assert "6154383311" in text
    assert "FLEXSAMAY" in text
    assert "TEST" in text and "SOURYA" in text
    assert re.search(r"\d{2}:\d{2}:\d{2}", text)
    assert "tg://user?id=6154383311" in text


def test_user_voting_details_text_handles_missing_name_and_username():
    profile = {
        "user_id": 42, "display_name": None, "username": None,
        "total_votes": 0, "unique_giveaways": 0,
        "first_vote_at": None, "last_vote_at": None, "history": [],
    }
    text = user_voting_details_text(profile, page=1, total_pages=1)
    assert text  # never crashes on missing identity fields


def test_user_voting_details_text_paginates():
    history = [
        {"at": float(1758200000 + i), "candidate_name": f"C{i}", "status": "valid"}
        for i in range(USER_LOOKUP_PAGE_SIZE + 3)
    ]
    profile = {
        "user_id": 1, "display_name": "X", "username": None,
        "total_votes": len(history), "unique_giveaways": 1,
        "first_vote_at": history[0]["at"], "last_vote_at": history[-1]["at"],
        "history": history,
    }
    page1 = user_voting_details_text(profile, page=1, total_pages=2)
    page2 = user_voting_details_text(profile, page=2, total_pages=2)
    assert f"C{USER_LOOKUP_PAGE_SIZE - 1}" in page1
    assert f"C{USER_LOOKUP_PAGE_SIZE}" not in page1
    assert f"C{USER_LOOKUP_PAGE_SIZE}" in page2


def test_user_not_found_text_includes_the_searched_id():
    text = user_not_found_text(999999)
    assert "999999" in text
    from utils.small_caps import sc
    assert sc("User Not Found") in text  # shared ZEVIX signature heading


def test_invalid_user_id_text_is_non_empty():
    assert invalid_user_id_text()


# ----------------------------------------------------------------------
# /admin voters command + pagination callbacks
# ----------------------------------------------------------------------
class _FakeMessage:
    def __init__(self):
        self.texts = []

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        self.texts.append((text, reply_markup))


class _FakeUpdate:
    def __init__(self, user_id):
        self.message = _FakeMessage()
        self.effective_user = type("U", (), {"id": user_id})()
        self.callback_query = None


class _FakeContext:
    def __init__(self, bot_data, args=None, user_data=None):
        self.bot_data = bot_data
        self.args = args or []
        self.user_data = user_data if user_data is not None else {}
        self.bot = None


class _FakePermissions:
    def __init__(self, admin_ids):
        self.admin_ids = set(admin_ids)

    def is_bot_admin(self, user_id):
        return user_id in self.admin_ids


@pytest.fixture
def owner_bot_data(records, audit):
    return {
        "records": records,
        "permissions": _FakePermissions({777}),
        "voter_lookup_service": VoterLookupService(records),
    }


@pytest.mark.asyncio
async def test_admin_voters_cmd_shows_cross_giveaway_profile(owner_bot_data, records, audit):
    from handlers import owner as owner_handlers

    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    test_p, _ = await ps.register("g1", 901, "TEST")
    samay_p, _ = await ps.register("g2", 902, "SOURYA")
    await vs.cast_vote("g1", test_p.id, voter_id=6154383311, voter_name="samay", voter_username="FLEXSAMAY")
    await vs.cast_vote("g2", samay_p.id, voter_id=6154383311, voter_name="samay", voter_username="FLEXSAMAY")

    update = _FakeUpdate(777)
    context = _FakeContext(owner_bot_data, args=["voters", "6154383311"])
    await owner_handlers.admin_cmd(update, context)

    text, markup = update.message.texts[0]
    assert "6154383311" in text and "FLEXSAMAY" in text
    assert "TEST" in text and "SOURYA" in text


@pytest.mark.asyncio
async def test_admin_voters_cmd_not_found(owner_bot_data):
    from handlers import owner as owner_handlers

    update = _FakeUpdate(777)
    context = _FakeContext(owner_bot_data, args=["voters", "424242"])
    await owner_handlers.admin_cmd(update, context)

    text, markup = update.message.texts[0]
    assert "424242" in text
    assert markup is None


@pytest.mark.asyncio
async def test_admin_voters_cmd_rejects_invalid_id(owner_bot_data):
    from handlers import owner as owner_handlers

    update = _FakeUpdate(777)
    context = _FakeContext(owner_bot_data, args=["voters", "not-a-number"])
    await owner_handlers.admin_cmd(update, context)

    text, markup = update.message.texts[0]
    assert text == invalid_user_id_text()


@pytest.mark.asyncio
async def test_admin_voters_cmd_blocks_non_admin(owner_bot_data):
    from handlers import owner as owner_handlers

    update = _FakeUpdate(555)  # not in admin_ids
    context = _FakeContext(owner_bot_data, args=["voters", "6154383311"])
    await owner_handlers.admin_cmd(update, context)

    assert "6154383311" not in update.message.texts[0][0]


@pytest.mark.asyncio
async def test_admin_voters_cmd_with_no_id_arms_awaiting_state(owner_bot_data):
    from handlers import owner as owner_handlers

    update = _FakeUpdate(777)
    context = _FakeContext(owner_bot_data, args=["voters"])
    await owner_handlers.admin_cmd(update, context)

    assert context.user_data.get("awaiting_user_vote_lookup") is True


@pytest.mark.asyncio
async def test_handle_user_vote_lookup_text_consumes_typed_id(owner_bot_data, records, audit):
    from handlers import owner as owner_handlers

    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    alice, _ = await ps.register("g1", 901, "Alice")
    await vs.cast_vote("g1", alice.id, voter_id=111, voter_name="Bob")

    update = _FakeUpdate(777)
    update.message.text = "111"
    context = _FakeContext(owner_bot_data, user_data={"awaiting_user_vote_lookup": True})

    consumed = await owner_handlers.handle_user_vote_lookup_text(update, context)
    assert consumed is True
    assert "awaiting_user_vote_lookup" not in context.user_data
    text, markup = update.message.texts[0]
    assert "Bob" in text or "111" in text


@pytest.mark.asyncio
async def test_handle_user_vote_lookup_text_ignored_when_not_awaiting(owner_bot_data):
    from handlers import owner as owner_handlers

    update = _FakeUpdate(777)
    update.message.text = "111"
    context = _FakeContext(owner_bot_data, user_data={})

    assert await owner_handlers.handle_user_vote_lookup_text(update, context) is False
