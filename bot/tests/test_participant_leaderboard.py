"""Coverage for private participant standings and voter pagination."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from handlers import participant_leaderboard as participant_handlers
from security.callbacks import encode
from services.leaderboard import LeaderboardService
from services.vote_service import VoteService


class _FakeChat:
    type = "private"


class _FakeQuery:
    def __init__(self, data, user_id):
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.message = SimpleNamespace(chat=_FakeChat())
        self.answers = []
        self.edited_text = None
        self.edited_markup = None

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text, parse_mode=None, reply_markup=None):
        self.edited_text = text
        self.edited_markup = reply_markup


class _FakeUpdate:
    def __init__(self, query, user_id):
        self.callback_query = query
        self.effective_user = SimpleNamespace(id=user_id)


class _FakeContext:
    def __init__(self, records):
        self.bot_data = {"records": records, "leaderboard": LeaderboardService(records)}


@pytest.mark.asyncio
async def test_entries_for_user_are_scoped_and_deduplicated(records):
    await records.save("GIVEAWAY", {"title": "First", "state": "ACTIVE"}, record_id="g1")
    await records.save("GIVEAWAY", {"title": "Second", "state": "ENDED"}, record_id="g2")
    old = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 101, "name": "Old"}, status="approved"
    )
    latest = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 101, "name": "Latest"}, status="approved"
    )
    pending = await records.save(
        "PARTICIPANT", {"giveaway_id": "g2", "telegram_id": 101, "name": "Pending"}, status="pending_review"
    )
    await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 202, "name": "Other"}, status="approved"
    )
    await records.save(
        "PARTICIPANT", {"giveaway_id": "g2", "telegram_id": 101, "name": "Rejected"}, status="rejected"
    )

    entries = await LeaderboardService(records).entries_for_user(101)
    assert {e["participant_id"] for e in entries} == {latest.id, pending.id}
    assert old.id not in {e["participant_id"] for e in entries}
    assert {e["giveaway_title"] for e in entries} == {"First", "Second"}


@pytest.mark.asyncio
async def test_voters_page_is_scoped_and_excludes_deducted_votes(records, audit):
    await records.save("GIVEAWAY", {"title": "Votes"}, record_id="g1")
    participant = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 101, "name": "Alice", "votes": 2}, status="approved"
    )
    other = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 202, "name": "Bob", "votes": 1}, status="approved"
    )
    service = VoteService(records, audit)
    withdrawn = await service.cast_vote("g1", participant.id, 501, voter_name="Mira", voter_username="mira_1")
    await service.cast_vote("g1", participant.id, 502, voter_name="Dev")
    await records.update(withdrawn.id, status="deducted")
    await service.cast_vote("g1", other.id, 503, voter_name="Other candidate voter")

    result = await LeaderboardService(records).voters_page("g1", participant.id, page=1, page_size=10)
    assert result["total"] == 1
    assert result["voters"][0]["name"] == "Dev"
    assert all(v["name"] != "Other candidate voter" for v in result["voters"])


@pytest.mark.asyncio
async def test_participant_can_view_standings_and_voters_privately(records, audit):
    await records.save("GIVEAWAY", {"title": "Test Cup", "state": "ACTIVE"}, record_id="g1")
    own = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 101, "name": "Alice", "votes": 1}, status="approved"
    )
    rival = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 202, "name": "Bob", "votes": 1}, status="approved"
    )
    await VoteService(records, audit).cast_vote("g1", rival.id, 501, voter_name="Mira", voter_username="mira_1")

    context = _FakeContext(records)
    standings = _FakeQuery(encode("p_lb", own.id, "1"), 101)
    await participant_handlers.participant_leaderboard_callback(_FakeUpdate(standings, 101), context)
    assert "Test Cup" in standings.edited_text
    assert "<b>1</b> vote(s) behind #1" in standings.edited_text

    voters = _FakeQuery(encode("p_voters", own.id, rival.id, "1"), 101)
    await participant_handlers.participant_voters_callback(_FakeUpdate(voters, 101), context)
    assert "Mira" in voters.edited_text
    assert "@mira_1" in voters.edited_text
    assert str(501) not in voters.edited_text


@pytest.mark.asyncio
async def test_non_participant_cannot_open_another_users_voter_list(records, audit):
    await records.save("GIVEAWAY", {"title": "Private Cup"}, record_id="g1")
    own = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 101, "name": "Alice"}, status="approved"
    )
    rival = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 202, "name": "Bob"}, status="approved"
    )
    await VoteService(records, audit).cast_vote("g1", rival.id, 501, voter_name="Mira")

    query = _FakeQuery(encode("p_voters", own.id, rival.id, "1"), 999)
    await participant_handlers.participant_voters_callback(
        _FakeUpdate(query, 999), _FakeContext(records)
    )
    assert query.edited_text is None
    assert any(alert for _text, alert in query.answers)


@pytest.mark.asyncio
async def test_my_participation_lists_only_callers_entries(records, audit):
    await records.save("GIVEAWAY", {"title": "Only mine"}, record_id="mine")
    await records.save("GIVEAWAY", {"title": "Not mine"}, record_id="other")
    await records.save(
        "PARTICIPANT", {"giveaway_id": "mine", "telegram_id": 101, "name": "Alice"}, status="approved"
    )
    await records.save(
        "PARTICIPANT", {"giveaway_id": "other", "telegram_id": 202, "name": "Bob"}, status="approved"
    )
    query = _FakeQuery("my_participation", 101)
    await participant_handlers.my_participation_callback(_FakeUpdate(query, 101), _FakeContext(records))
    assert "Only mine" in query.edited_text
    assert "Not mine" not in query.edited_text
