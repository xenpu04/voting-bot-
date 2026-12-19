"""
tests/test_contestant_publish.py
BUG 7 from the audit: an approved participant never got published to the
voting channel at all — approval only updated the database and DMed them.
Confirms:
  - approval now publishes a contestant profile
  - a second publish attempt (double-tap Approve, a restart, a repeated
    background scan) never creates a duplicate channel post
  - concurrent publish attempts for the same participant still only ever
    produce ONE contestant card, alongside the campaign's single live leaderboard
"""
from __future__ import annotations
import asyncio
import time
import pytest
from telegram.error import TelegramError
from services.giveaway_service import GiveawayService
from services.participant_service import ParticipantService
from services.contestant_service import ContestantService
from services.moderation_pipeline import ModerationOutcome


class FixedModeration:
    def __init__(self, outcome):
        self.outcome = outcome

    async def evaluate(self, name):
        return self.outcome, "test"


class FakeSentMessage:
    def __init__(self, message_id):
        self.message_id = message_id


class FakeBot:
    def __init__(self):
        self.sent = []
        self.markups = []
        self.deleted = []
        self.edited = []
        self._next_id = 1

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text))
        self.markups.append(reply_markup)
        msg = FakeSentMessage(self._next_id)
        self._next_id += 1
        return msg

    async def edit_message_text(self, chat_id, message_id, text, parse_mode=None):
        self.edited.append((chat_id, message_id, text))

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))


HOST_ID = 1
CHANNEL_ID = -100555


def _contestant_posts(bot):
    return [message for message in bot.sent if "Nᴀᴍᴇ:" in message[1]]


def _leaderboard_posts(bot):
    return [message for message in bot.sent if "LIVE TOP 3 LEADERBOARD" in message[1]]


async def _setup(records, audit):
    gs = GiveawayService(records, audit)
    giveaway = await gs.create_giveaway(HOST_ID, CHANNEL_ID, {"title": "GW"})
    ps = ParticipantService(records, audit, FixedModeration(ModerationOutcome.APPROVE))
    cs = ContestantService(records, gs, ps)
    rec, status = await ps.register(giveaway.id, 42, "Alice")
    assert status == "approved"
    return giveaway, ps, cs, rec


@pytest.mark.asyncio
async def test_approval_publishes_contestant_to_channel(records, audit):
    giveaway, ps, cs, rec = await _setup(records, audit)
    bot = FakeBot()

    published = await cs.publish_if_needed(bot, giveaway.id, rec.id)

    assert published is True
    assert len(_contestant_posts(bot)) == 1
    assert len(_leaderboard_posts(bot)) == 1
    assert bot.sent[0][0] == CHANNEL_ID
    updated = await records.get(rec.id)
    assert updated.data["published"] is True
    assert updated.data["message_id"] == 1


@pytest.mark.asyncio
async def test_double_click_approve_never_duplicates_the_post(records, audit):
    giveaway, ps, cs, rec = await _setup(records, audit)
    bot = FakeBot()

    first = await cs.publish_if_needed(bot, giveaway.id, rec.id)
    second = await cs.publish_if_needed(bot, giveaway.id, rec.id)  # e.g. double-tapped Approve

    assert first is True
    assert second is False
    assert len(_contestant_posts(bot)) == 1  # no duplicate contestant card
    assert len(_leaderboard_posts(bot)) == 1  # one persistent leaderboard post


@pytest.mark.asyncio
async def test_restart_safe_republish_does_not_duplicate(records, audit):
    """Simulates a bot restart: a fresh ContestantService instance (as if
    the process restarted) still sees the persisted CONTESTANT_PUBLISH
    record and refuses to post again."""
    giveaway, ps, cs, rec = await _setup(records, audit)
    bot = FakeBot()
    await cs.publish_if_needed(bot, giveaway.id, rec.id)

    gs2 = GiveawayService(records, audit)
    cs2 = ContestantService(records, gs2, ps)  # fresh instance, same persisted records
    again = await cs2.publish_if_needed(bot, giveaway.id, rec.id)

    assert again is False
    assert len(_contestant_posts(bot)) == 1
    assert len(_leaderboard_posts(bot)) == 1


@pytest.mark.asyncio
async def test_concurrent_publish_attempts_produce_exactly_one_post(records, audit):
    giveaway, ps, cs, rec = await _setup(records, audit)
    bot = FakeBot()

    results = await asyncio.gather(*[
        cs.publish_if_needed(bot, giveaway.id, rec.id) for _ in range(5)
    ])

    assert sum(1 for r in results if r) == 1
    assert len(_contestant_posts(bot)) == 1
    assert len(_leaderboard_posts(bot)) == 1


@pytest.mark.asyncio
async def test_pending_or_rejected_participant_is_never_published(records, audit):
    gs = GiveawayService(records, audit)
    giveaway = await gs.create_giveaway(HOST_ID, CHANNEL_ID, {"title": "GW"})
    ps = ParticipantService(records, audit, FixedModeration(ModerationOutcome.REJECT))
    cs = ContestantService(records, gs, ps)
    rec, status = await ps.register(giveaway.id, 43, "Bob")
    assert status == "rejected"

    bot = FakeBot()
    published = await cs.publish_if_needed(bot, giveaway.id, rec.id)

    assert published is False
    assert len(bot.sent) == 0



@pytest.mark.asyncio
async def test_public_channel_card_contains_channel_and_vote_links(records, audit):
    from types import SimpleNamespace

    giveaway, ps, cs, rec = await _setup(records, audit)

    class PublicChannelBot(FakeBot):
        username = "TestVoteBot"

        async def get_chat(self, chat_id):
            return SimpleNamespace(title="ZEVIX Voting Channel", username="zevix_voting")

    bot = PublicChannelBot()
    assert await cs.publish_if_needed(bot, giveaway.id, rec.id)

    card = bot.sent[0][1]
    assert 'href="https://t.me/zevix_voting"' in card
    assert "ZEVIX Voting Channel" in card

    vote_markup = bot.markups[0]
    vote_button = vote_markup.inline_keyboard[0][0]
    assert vote_button.url == f"https://t.me/TestVoteBot?start=vote_{rec.id}"

    stored = await records.get(rec.id)
    assert stored.data["channel_url"] == "https://t.me/zevix_voting"
    assert stored.data["channel_title"] == "ZEVIX Voting Channel"


@pytest.mark.asyncio
async def test_private_channel_uses_only_an_existing_invite_link(records, audit):
    from types import SimpleNamespace

    giveaway, ps, cs, rec = await _setup(records, audit)

    class PrivateChannelBot(FakeBot):
        async def get_chat(self, chat_id):
            return SimpleNamespace(
                title="Private Voting Channel",
                username=None,
                invite_link="https://t.me/+existing-invite",
            )

    bot = PrivateChannelBot()
    assert await cs.publish_if_needed(bot, giveaway.id, rec.id)

    card = bot.sent[0][1]
    assert 'href="https://t.me/+existing-invite"' in card
    assert "Private Voting Channel" in card


@pytest.mark.asyncio
async def test_failed_channel_post_is_alerted_and_automatically_retryable(records, audit):
    giveaway, ps, cs, rec = await _setup(records, audit)

    class FailOnceBot(FakeBot):
        def __init__(self):
            super().__init__()
            self.failed_once = False

        async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
            if "Nᴀᴍᴇ:" in text and not self.failed_once:
                self.failed_once = True
                raise TelegramError("not enough rights to send text messages")
            return await super().send_message(
                chat_id, text, parse_mode=parse_mode, reply_markup=reply_markup
            )

    bot = FailOnceBot()
    first = await cs.publish_if_needed(bot, giveaway.id, rec.id)
    assert first is False
    assert not _contestant_posts(bot)
    stored = await records.get(rec.id)
    assert stored.data["published"] is False

    claims = await records.find("CONTESTANT_PUBLISH", participant_id=rec.id)
    assert len(claims) == 1
    assert claims[0].status == "failed"
    assert claims[0].data["failure_notified"] is True
    assert any("CONTESTANT CARD NOT PUBLISHED" in row[1] for row in bot.sent if len(row) > 1)

    retried = await cs.retry_failed_publications(bot, now=time.time() + 7200, limit=10)
    assert retried == 1
    assert len(_contestant_posts(bot)) == 1
    assert len(_leaderboard_posts(bot)) == 1
    stored = await records.get(rec.id)
    assert stored.data["published"] is True


@pytest.mark.asyncio
async def test_new_participant_moves_leaderboard_to_bottom_and_deletes_old_post(records, audit):
    giveaway, ps, cs, first = await _setup(records, audit)
    bot = FakeBot()

    assert await cs.publish_if_needed(bot, giveaway.id, first.id)
    first_board = (await records.get(giveaway.id)).data["live_leaderboard_message_id"]

    second, status = await ps.register(giveaway.id, 43, "Bob")
    assert status == "approved"
    assert await cs.publish_if_needed(bot, giveaway.id, second.id)

    latest = await records.get(giveaway.id)
    second_board = latest.data["live_leaderboard_message_id"]
    board_posts = _leaderboard_posts(bot)

    assert len(board_posts) == 2
    assert second_board != first_board
    assert bot.deleted == [(CHANNEL_ID, first_board)]
    assert bot.sent[-1][1].startswith("🏆 <b>LIVE TOP 3 LEADERBOARD</b>")
    assert latest.data["live_leaderboard_channel_id"] == CHANNEL_ID


@pytest.mark.asyncio
async def test_message_not_modified_does_not_create_another_leaderboard_post(records, audit):
    giveaway, ps, cs, participant = await _setup(records, audit)

    class NotModifiedBot(FakeBot):
        async def edit_message_text(self, chat_id, message_id, text, parse_mode=None):
            raise TelegramError("Message is not modified")

    bot = NotModifiedBot()
    assert await cs.publish_if_needed(bot, giveaway.id, participant.id)
    board_id = (await records.get(giveaway.id)).data["live_leaderboard_message_id"]
    posts_before = len(_leaderboard_posts(bot))

    assert await cs.refresh_live_leaderboard(bot, giveaway.id)

    latest = await records.get(giveaway.id)
    assert len(_leaderboard_posts(bot)) == posts_before
    assert latest.data["live_leaderboard_message_id"] == board_id
    assert latest.data["live_leaderboard_message_ids"] == [board_id]


@pytest.mark.asyncio
async def test_vote_refresh_retries_cleanup_of_older_tracked_leaderboards(records, audit):
    giveaway, ps, cs, participant = await _setup(records, audit)
    await records.update(
        giveaway.id,
        data={
            "live_leaderboard_message_id": 200,
            "live_leaderboard_channel_id": CHANNEL_ID,
            "live_leaderboard_message_ids": [100, 200],
        },
    )

    class EditAndCleanupBot(FakeBot):
        async def delete_message(self, chat_id, message_id):
            self.deleted.append((chat_id, message_id))

    bot = EditAndCleanupBot()
    assert await cs.refresh_live_leaderboard(bot, giveaway.id)

    latest = await records.get(giveaway.id)
    assert bot.deleted == [(CHANNEL_ID, 100)]
    assert latest.data["live_leaderboard_message_ids"] == [200]


@pytest.mark.asyncio
async def test_failed_leaderboard_delete_is_retained_and_retried(records, audit):
    giveaway, ps, cs, first = await _setup(records, audit)

    class FailOnceDeleteBot(FakeBot):
        def __init__(self):
            super().__init__()
            self.fail_once = True

        async def delete_message(self, chat_id, message_id):
            if message_id == 2 and self.fail_once:
                self.fail_once = False
                raise TelegramError("not enough rights to delete messages")
            await super().delete_message(chat_id, message_id)

    bot = FailOnceDeleteBot()
    assert await cs.publish_if_needed(bot, giveaway.id, first.id)
    first_board = (await records.get(giveaway.id)).data["live_leaderboard_message_id"]
    assert first_board == 2

    second, status = await ps.register(giveaway.id, 43, "Bob")
    assert status == "approved"
    assert await cs.publish_if_needed(bot, giveaway.id, second.id)

    after_reposition = await records.get(giveaway.id)
    new_board = after_reposition.data["live_leaderboard_message_id"]
    assert after_reposition.data["live_leaderboard_message_ids"] == [new_board, first_board]

    # An ordinary vote refresh edits the current board and retries deletion
    # of every stale board that was retained after the earlier permission error.
    assert await cs.refresh_live_leaderboard(bot, giveaway.id)
    latest = await records.get(giveaway.id)
    assert bot.deleted == [(CHANNEL_ID, first_board)]
    assert latest.data["live_leaderboard_message_ids"] == [new_board]


@pytest.mark.asyncio
async def test_vote_refresh_edits_contestant_card_before_live_board(records, audit):
    giveaway, ps, cs, participant = await _setup(records, audit)

    class OrderingBot(FakeBot):
        async def edit_message_reply_markup(self, chat_id, message_id, reply_markup=None):
            self.edited.append(("card", chat_id, message_id))

        async def edit_message_text(self, chat_id, message_id, text, parse_mode=None):
            self.edited.append(("leaderboard", chat_id, message_id))

    bot = OrderingBot()
    assert await cs.publish_if_needed(bot, giveaway.id, participant.id)
    board_id = (await records.get(giveaway.id)).data["live_leaderboard_message_id"]

    await records.update(participant.id, data={"channel_id": CHANNEL_ID, "message_id": 900})
    await cs.refresh_card(bot, participant.id)

    assert bot.edited[-2][0] == "card"
    assert bot.edited[-1] == ("leaderboard", CHANNEL_ID, board_id)
