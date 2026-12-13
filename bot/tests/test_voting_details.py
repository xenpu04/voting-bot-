"""
tests/test_voting_details.py
Covers the Premium "🔎 Check Voting Details" feature (the renamed Export
button): the log must record WHO voted for WHOM and WHEN, with the time
exact to the second.
"""
from __future__ import annotations
import csv
import io
import re
import time

import pytest

from services.vote_service import VoteService
from services.participant_service import ParticipantService
from services.export_service import ExportService
from services.moderation_pipeline import ModerationOutcome
from utils.formatting import fmt_time_exact, voting_details_text


class AlwaysApproveModeration:
    async def evaluate(self, name):
        return ModerationOutcome.APPROVE, "test"


@pytest.mark.asyncio
async def test_voting_details_records_voter_target_and_exact_time(records, audit):
    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    export = ExportService(records)

    alice, _ = await ps.register("g1", 901, "Alice")
    before = time.time()
    await vs.cast_vote("g1", alice.id, voter_id=111, voter_name="Bob Voter", voter_username="bobv")
    after = time.time()

    rows = await export.voting_details("g1")
    assert len(rows) == 1
    row = rows[0]
    assert row["voter_id"] == 111
    assert row["voter_name"] == "Bob Voter"
    assert row["voter_username"] == "bobv"
    assert row["voted_for"] == "Alice"
    assert row["kind"] == "VOTE"
    # The timestamp is the real moment the vote landed, not export time.
    assert before <= row["at"] <= after


@pytest.mark.asyncio
async def test_voting_details_includes_host_manual_adjustments(records, audit):
    """A host adding votes by hand must show up in the same log, otherwise
    the log can't be reconciled against the leaderboard total."""
    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    export = ExportService(records)

    alice, _ = await ps.register("g1", 901, "Alice")
    await vs.cast_vote("g1", alice.id, voter_id=111, voter_name="Bob")
    await vs.add_manual_vote("g1", alice.id, host_id=555, amount=5)
    await vs.remove_manual_vote("g1", alice.id, host_id=555, amount=2)

    rows = await export.voting_details("g1")
    kinds = [r["kind"] for r in rows]
    assert kinds == ["VOTE", "HOST_ADD", "HOST_REMOVE"]     # chronological
    assert [r["amount"] for r in rows] == [1, 5, -2]
    assert sum(r["amount"] for r in rows) == (await records.get(alice.id)).data["votes"]


@pytest.mark.asyncio
async def test_voting_details_marks_deducted_votes(records, audit):
    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    export = ExportService(records)

    alice, _ = await ps.register("g1", 901, "Alice")
    await vs.cast_vote("g1", alice.id, voter_id=111, voter_name="Bob")
    await vs.deduct_for_membership_leave("g1", voter_id=111, participant_id=alice.id)

    rows = await export.voting_details("g1")
    assert rows[0]["status"] == "deducted"
    assert rows[0]["deduction_reason"] == "left_required_channel"


@pytest.mark.asyncio
async def test_voting_details_csv_has_second_level_timestamps(records, audit):
    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    export = ExportService(records)

    alice, _ = await ps.register("g1", 901, "Alice")
    await vs.cast_vote("g1", alice.id, voter_id=111, voter_name="Bob Voter")

    raw = (await export.voting_details_csv("g1")).decode("utf-8-sig")
    reader = list(csv.reader(io.StringIO(raw)))
    header, row = reader[0], reader[1]

    assert header[:2] == ["#", "Exact Time"]
    assert "Voter Name" in header and "Voted For" in header
    assert row[header.index("Voter Name")] == "Bob Voter"
    assert row[header.index("Voted For")] == "Alice"
    # HH:MM:SS — the whole point of the feature
    assert re.search(r"\d{2}:\d{2}:\d{2}", row[header.index("Exact Time")])


@pytest.mark.asyncio
async def test_voting_details_xlsx_is_a_real_workbook(records, audit):
    from openpyxl import load_workbook

    vs = VoteService(records, audit)
    ps = ParticipantService(records, audit, AlwaysApproveModeration())
    export = ExportService(records)

    alice, _ = await ps.register("g1", 901, "Alice")
    await vs.cast_vote("g1", alice.id, voter_id=111, voter_name="Bob Voter")

    wb = load_workbook(io.BytesIO(await export.voting_details_xlsx("g1")))
    ws = wb.active
    assert ws.title == "Voting Details"
    values = [c.value for c in ws[2]]
    assert "Bob Voter" in values and "Alice" in values


def test_fmt_time_exact_includes_seconds():
    assert re.search(r"\d{2}:\d{2}:\d{2}", fmt_time_exact(1758200000.123))
    assert fmt_time_exact(None) == "—"


def test_voting_details_text_falls_back_to_id_when_name_missing():
    """Older votes were stored without a name — the screen shows the id
    rather than inventing one."""
    rows = [{
        "at": 1758200000.0, "kind": "VOTE", "voter_id": 111,
        "voter_name": "", "voter_username": "", "participant_id": "p1",
        "voted_for": "Alice", "voted_for_telegram_id": 901, "amount": 1,
        "status": "valid", "restored": False, "deduction_reason": "",
    }]
    text = voting_details_text("Test GW", rows, page=1, total_pages=1)
    assert "111" in text
    from utils.small_caps import sc
    assert sc("name not recorded") in text


def test_voting_details_text_handles_empty_log():
    text = voting_details_text("Test GW", [], page=1, total_pages=1)
    assert text  # no crash, no blank screen


# ----------------------------------------------------------------------
# /votingdetails command (the typed form of the dashboard button)
# ----------------------------------------------------------------------
class _FakeMessage:
    def __init__(self):
        self.texts = []
        self.documents = []

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        self.texts.append(text)

    async def reply_document(self, document, caption=None):
        self.documents.append(caption)


class _FakeUpdate:
    def __init__(self, user_id):
        self.message = _FakeMessage()
        self.effective_user = type("U", (), {"id": user_id})()


class _FakeContext:
    def __init__(self, bot_data, args):
        self.bot_data = bot_data
        self.args = args
        self.bot = None


class _FakePremium:
    def __init__(self, active=True):
        self.active = active

    async def is_active(self, user_id):
        return self.active


@pytest.fixture
def cmd_bot_data(records, audit):
    from services.giveaway_service import GiveawayService
    from services.anti_abuse import AntiAbuseService
    return {
        "giveaway_service": GiveawayService(records, audit),
        "participant_service": ParticipantService(records, audit, AlwaysApproveModeration()),
        "vote_service": VoteService(records, audit),
        "export_service": ExportService(records),
        "anti_abuse": AntiAbuseService(),
        "premium_service": _FakePremium(active=True),
    }


@pytest.mark.asyncio
async def test_votingdetails_cmd_shows_voter_target_and_seconds(cmd_bot_data):
    from handlers import host as host_handlers
    HOST = 555
    g = await cmd_bot_data["giveaway_service"].create_giveaway(HOST, -100111, {"title": "GW"})
    rec, _ = await cmd_bot_data["participant_service"].register(g.id, 901, "Alice")
    await cmd_bot_data["vote_service"].cast_vote(g.id, rec.id, 111, voter_name="Bob Voter")

    update = _FakeUpdate(HOST)
    await host_handlers.votingdetails_cmd(update, _FakeContext(cmd_bot_data, [g.id]))

    text = update.message.texts[0]
    assert "Bob Voter" in text and "Alice" in text
    assert re.search(r"\d{2}:\d{2}:\d{2}", text)


@pytest.mark.asyncio
async def test_votingdetails_cmd_blocks_non_host(cmd_bot_data):
    from handlers import host as host_handlers
    HOST = 555
    g = await cmd_bot_data["giveaway_service"].create_giveaway(HOST, -100111, {"title": "GW"})
    rec, _ = await cmd_bot_data["participant_service"].register(g.id, 901, "Alice")
    await cmd_bot_data["vote_service"].cast_vote(g.id, rec.id, 111, voter_name="Bob Voter")

    update = _FakeUpdate(999)   # not the host
    await host_handlers.votingdetails_cmd(update, _FakeContext(cmd_bot_data, [g.id]))

    assert "Bob Voter" not in update.message.texts[0]


@pytest.mark.asyncio
async def test_votingdetails_cmd_blocks_non_premium(cmd_bot_data):
    from handlers import host as host_handlers
    HOST = 555
    cmd_bot_data["premium_service"] = _FakePremium(active=False)
    g = await cmd_bot_data["giveaway_service"].create_giveaway(HOST, -100111, {"title": "GW"})
    rec, _ = await cmd_bot_data["participant_service"].register(g.id, 901, "Alice")
    await cmd_bot_data["vote_service"].cast_vote(g.id, rec.id, 111, voter_name="Bob Voter")

    update = _FakeUpdate(HOST)
    await host_handlers.votingdetails_cmd(update, _FakeContext(cmd_bot_data, [g.id]))

    assert "Bob Voter" not in update.message.texts[0]
    assert "Premium" in update.message.texts[0]


@pytest.mark.asyncio
async def test_votingdetails_cmd_sends_file_when_format_given(cmd_bot_data):
    from handlers import host as host_handlers
    HOST = 555
    g = await cmd_bot_data["giveaway_service"].create_giveaway(HOST, -100111, {"title": "GW"})
    rec, _ = await cmd_bot_data["participant_service"].register(g.id, 901, "Alice")
    await cmd_bot_data["vote_service"].cast_vote(g.id, rec.id, 111, voter_name="Bob Voter")

    update = _FakeUpdate(HOST)
    await host_handlers.votingdetails_cmd(update, _FakeContext(cmd_bot_data, [g.id, "csv"]))

    assert len(update.message.documents) == 1
    assert update.message.texts == []
