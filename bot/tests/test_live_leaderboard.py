"""Regression coverage for reconciled manual vote totals and live channel boards."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from services.contestant_service import ContestantService
from services.giveaway_service import GiveawayService
from services.leaderboard import LeaderboardService
from services.vote_service import VoteService


@pytest.mark.asyncio
async def test_leaderboard_reconciles_normal_and_manual_vote_ledger(records):
    await records.save(
        "GIVEAWAY",
        {"title": "Test Giveaway", "channel_id": -100123, "state": "ACTIVE"},
        record_id="ledger-giveaway",
    )
    participant = await records.save(
        "PARTICIPANT",
        {
            "giveaway_id": "ledger-giveaway",
            "telegram_id": 9001,
            "name": "Sakshi",
            "votes": 51,
        },
        status="approved",
    )
    for voter_id in range(10000, 10094):
        await records.save(
            "VOTE",
            {
                "giveaway_id": "ledger-giveaway",
                "participant_id": participant.id,
                "voter_id": voter_id,
                "kind": "NORMAL",
            },
            status="valid",
        )
    await records.save(
        "MANUAL_VOTE",
        {
            "giveaway_id": "ledger-giveaway",
            "participant_id": participant.id,
            "host_id": 1,
            "amount": 100,
            "direction": "ADD",
        },
        status="valid",
    )

    leaderboard = LeaderboardService(records)
    ranked = await leaderboard.top("ledger-giveaway", limit=3)
    live_text = await leaderboard.live_text("ledger-giveaway", "Test Giveaway")

    assert ranked[0].data["votes"] == 194
    assert "194</b> votes" in live_text
    assert "Total votes: <b>194</b>" in live_text


@pytest.mark.asyncio
async def test_leaderboard_uses_net_manual_adjustments_and_ignores_undone(records):
    await records.save(
        "GIVEAWAY",
        {"title": "Test Giveaway", "channel_id": -100123, "state": "ACTIVE"},
        record_id="net-giveaway",
    )
    participant = await records.save(
        "PARTICIPANT",
        {"giveaway_id": "net-giveaway", "telegram_id": 9002, "name": "Contestant", "votes": 900},
        status="approved",
    )
    for voter_id in range(20000, 20010):
        await records.save(
            "VOTE",
            {"giveaway_id": "net-giveaway", "participant_id": participant.id, "voter_id": voter_id},
            status="valid",
        )
    await records.save(
        "MANUAL_VOTE",
        {
            "giveaway_id": "net-giveaway",
            "participant_id": participant.id,
            "host_id": 1,
            "amount": 100,
            "direction": "ADD",
        },
        status="valid",
    )
    await records.save(
        "MANUAL_VOTE",
        {
            "giveaway_id": "net-giveaway",
            "participant_id": participant.id,
            "host_id": 1,
            "amount": 5,
            "direction": "REMOVE",
        },
        status="valid",
    )
    await records.save(
        "MANUAL_VOTE",
        {
            "giveaway_id": "net-giveaway",
            "participant_id": participant.id,
            "host_id": 1,
            "amount": 50,
            "direction": "ADD",
            "undone": True,
        },
        status="valid",
    )

    ranked = await LeaderboardService(records).top("net-giveaway", limit=1)
    assert ranked[0].data["votes"] == 105


class FakeLeaderboardBot:
    def __init__(self):
        self.next_message_id = 100
        self.sent = []
        self.text_edits = []
        self.markup_edits = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        message = SimpleNamespace(message_id=self.next_message_id)
        self.next_message_id += 1
        self.sent.append((chat_id, text, parse_mode))
        return message

    async def edit_message_text(self, chat_id, message_id, text, parse_mode=None):
        self.text_edits.append((chat_id, message_id, text, parse_mode))
        return SimpleNamespace(message_id=message_id)

    async def edit_message_reply_markup(self, chat_id, message_id, reply_markup=None):
        self.markup_edits.append((chat_id, message_id, reply_markup))
        return SimpleNamespace(message_id=message_id)


@pytest.mark.asyncio
async def test_live_leaderboard_is_one_post_and_refreshes_after_manual_votes(records, audit):
    await records.save(
        "GIVEAWAY",
        {"title": "Live Giveaway", "channel_id": -100555, "state": "ACTIVE"},
        record_id="live-giveaway",
    )
    participant = await records.save(
        "PARTICIPANT",
        {
            "giveaway_id": "live-giveaway",
            "telegram_id": 9003,
            "name": "Sakshi",
            "votes": 0,
            "channel_id": -100555,
            "message_id": 77,
        },
        status="approved",
    )
    giveaway_service = GiveawayService(records, audit)
    participant_service = SimpleNamespace(records=records)
    contestant_service = ContestantService(records, giveaway_service, participant_service)
    bot = FakeLeaderboardBot()

    assert await contestant_service.refresh_live_leaderboard(bot, "live-giveaway")
    first_board_message_id = 100
    await VoteService(records, audit).add_manual_vote(
        "live-giveaway", participant.id, host_id=1, amount=100
    )
    assert await contestant_service.refresh_card(bot, participant.id)

    assert len(bot.sent) == 1
    assert bot.text_edits[-1][1] == first_board_message_id
    assert "100</b> votes" in bot.text_edits[-1][2]
    assert bot.markup_edits[-1][1] == 77


@pytest.mark.asyncio
async def test_participant_vote_adjustments_are_atomic_under_concurrency(records):
    participant = await records.save(
        "PARTICIPANT",
        {"giveaway_id": "atomic-giveaway", "telegram_id": 9004, "name": "Concurrent", "votes": 0},
        status="approved",
    )
    await asyncio.gather(
        *(records.adjust_participant_votes(participant.id, 1) for _ in range(75))
    )
    stored = await records.get(participant.id)
    assert stored.data["votes"] == 75



@pytest.mark.asyncio
async def test_manual_vote_refreshes_live_board_even_without_contestant_card(records, audit):
    await records.save(
        "GIVEAWAY",
        {"title": "Unpublished Entry", "channel_id": -100777, "state": "ACTIVE"},
        record_id="unpublished-giveaway",
    )
    participant = await records.save(
        "PARTICIPANT",
        {
            "giveaway_id": "unpublished-giveaway",
            "telegram_id": 9005,
            "name": "Unpublished",
            "votes": 0,
        },
        status="approved",
    )
    giveaway_service = GiveawayService(records, audit)
    contestant_service = ContestantService(
        records, giveaway_service, SimpleNamespace(records=records)
    )
    bot = FakeLeaderboardBot()
    await VoteService(records, audit).add_manual_vote(
        "unpublished-giveaway", participant.id, host_id=1, amount=37
    )

    refreshed = await contestant_service.refresh_card(bot, participant.id)

    assert refreshed is False  # no individual channel card exists yet
    assert len(bot.sent) == 1
    assert "37</b> votes" in bot.sent[0][1]
