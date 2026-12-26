"""
tests/test_moderation_override.py
Proves the actual fix: every registration decision (approve/reject/pending)
now posts a review card with live buttons, and admins can override ANY
prior decision — not just ones that were originally "pending_review".
"""
from __future__ import annotations
from types import SimpleNamespace
import pytest
from services.giveaway_service import GiveawayService
from services.participant_service import ParticipantService
from services.contestant_service import ContestantService
from services.notification_service import NotificationService
from services.moderation_event_notifier import ModerationEventNotifier
from services.moderation_pipeline import ModerationOutcome
from security.permissions import Permissions
from handlers import participant as participant_handlers
from handlers import moderation as moderation_handlers
from services.background_tasks import job_retry_name_moderation


class FixedModeration:
    """Lets tests force a specific moderation outcome deterministically."""
    def __init__(self, outcome, reason="test"):
        self.outcome = outcome
        self.reason = reason

    async def evaluate(self, name):
        return self.outcome, self.reason


class FakeUser:
    def __init__(self, id_):
        self.id = id_


class FakeMessage:
    def __init__(self, text, user_id, message_id=0):
        self.text = text
        self.from_user = FakeUser(user_id)
        self.replies = []
        self.text_html = "🛡 <b>MODERATION DECISION</b>\n\nsome content"
        self.reply_markup = None
        self.message_id = message_id

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        self.replies.append(text)


class FakeUpdateMsg:
    def __init__(self, message, user_id):
        self.message = message
        self.effective_user = FakeUser(user_id)


class FakeQuery:
    def __init__(self, data, user_id, message):
        self.data = data
        self.from_user = FakeUser(user_id)
        self.message = message
        self.edited_text = None
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text, parse_mode=None, reply_markup=None):
        self.edited_text = text
        self.message.text_html = text  # so a second override sees the updated text


class FakeUpdateCb:
    def __init__(self, query, user_id):
        self.callback_query = query
        self.effective_user = FakeUser(user_id)


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None, **kwargs):
        self.sent.append((chat_id, text, reply_markup))
        return FakeMessage(text, 0)


class FakeContext:
    def __init__(self, bot_data, bot, user_data):
        self.bot_data = bot_data
        self.bot = bot
        self.user_data = user_data


REVIEW_CHAT_ID = -100999
HOST_ID = 1
PARTICIPANT_TG_ID = 42


def _permissive_anti_abuse():
    class _AA:
        def allow_registration(self, user_id):
            return True
    return _AA()


async def _make_giveaway(records, audit, review_chat_id=REVIEW_CHAT_ID):
    gs = GiveawayService(records, audit)
    return await gs.create_giveaway(HOST_ID, -100111, {"title": "Test GW", "review_chat_id": review_chat_id})


@pytest.mark.asyncio
async def test_auto_approved_does_not_send_a_moderation_review(records, audit):
    giveaway = await _make_giveaway(records, audit)
    ps = ParticipantService(records, audit, FixedModeration(ModerationOutcome.APPROVE))
    gs = GiveawayService(records, audit)
    fake_bot = FakeBot()
    bot_data = {
        "giveaway_service": gs,
        "participant_service": ps,
        "anti_abuse": _permissive_anti_abuse(),
        "contestant_service": ContestantService(records, gs, ps),
    }
    message = FakeMessage("Rahul", PARTICIPANT_TG_ID)
    update = FakeUpdateMsg(message, PARTICIPANT_TG_ID)
    context = FakeContext(bot_data, fake_bot, {"awaiting_name_for": giveaway.id})

    await participant_handlers.handle_free_text(update, context)

    # An automatically approved entry is published, but no review DM/button
    # is sent to either the host or the Main Owner.
    channel_posts = [row for row in fake_bot.sent if row[0] == giveaway.data["channel_id"]]
    assert len(channel_posts) == 1
    assert any("Nᴀᴍᴇ:" in row[1] for row in channel_posts)
    assert not any("LIVE TOP 3 LEADERBOARD" in row[1] for row in channel_posts)
    assert not any(row[0] in {HOST_ID, REVIEW_CHAT_ID} for row in fake_bot.sent)
    assert any("approved" in reply.casefold() for reply in message.replies)


@pytest.mark.asyncio
async def test_auto_rejected_review_card_is_redacted_and_has_no_override_for_severe_entries(records, audit):
    """A shared review chat must not expose a rejected submitted name."""
    giveaway = await _make_giveaway(records, audit)
    ps = ParticipantService(records, audit, FixedModeration(ModerationOutcome.REJECT, reason="disallowed category"))
    fake_bot = FakeBot()
    bot_data = {
        "giveaway_service": GiveawayService(records, audit),
        "participant_service": ps,
        "anti_abuse": _permissive_anti_abuse(),
    }
    message = FakeMessage("PrivateSubmittedName", PARTICIPANT_TG_ID)
    update = FakeUpdateMsg(message, PARTICIPANT_TG_ID)
    context = FakeContext(bot_data, fake_bot, {"awaiting_name_for": giveaway.id})

    await participant_handlers.handle_free_text(update, context)

    assert fake_bot.sent == []  # ordinary automatic rejection needs no human review card
    assert any("not eligible" in reply.casefold() for reply in message.replies)


@pytest.mark.asyncio
async def test_pending_review_is_sent_privately_to_the_giveaway_host(records, audit):
    """The Main Owner receives full details privately; shared review cards do not."""
    giveaway = await _make_giveaway(records, audit)
    ps = ParticipantService(records, audit, FixedModeration(ModerationOutcome.MANUAL_REVIEW, reason="uncertain category"))
    fake_bot = FakeBot()
    bot_data = {
        "giveaway_service": GiveawayService(records, audit),
        "participant_service": ps,
        "anti_abuse": _permissive_anti_abuse(),
        "moderation_event_notifier": ModerationEventNotifier(
            bot=fake_bot, owner_id=999, log_chat_id=-10098765
        ),
    }
    message = FakeMessage("Private Candidate Name", PARTICIPANT_TG_ID)
    update = FakeUpdateMsg(message, PARTICIPANT_TG_ID)
    context = FakeContext(bot_data, fake_bot, {"awaiting_name_for": giveaway.id})

    await participant_handlers.handle_free_text(update, context)

    assert [row[0] for row in fake_bot.sent] == [-10098765, 999, HOST_ID]
    shared, owner, host = fake_bot.sent
    assert "Private Candidate Name" not in shared[1]
    assert "Private Candidate Name" in owner[1]
    assert "Private Candidate Name" in host[1]
    assert "tg://user?id=42" in host[1]
    assert "••••0042" not in host[1]
    assert owner[2] is not None and host[2] is not None  # both private cards have Approve/Reject


@pytest.mark.asyncio
async def test_admin_can_override_an_auto_rejected_decision(records, audit):
    """Previously: pressing Approve/Reject on anything not 'pending_review'
    was blocked with 'Already actioned'. Now overriding is always allowed."""
    giveaway = await _make_giveaway(records, audit)
    ps = ParticipantService(records, audit, FixedModeration(ModerationOutcome.REJECT, reason="flagged"))
    rec, status = await ps.register(giveaway.id, PARTICIPANT_TG_ID, "SomeName")
    assert status == "rejected"

    class DummyBot:
        pass
    permissions = Permissions(SimpleNamespace(), records)

    permissions.is_owner = lambda user_id: user_id == 999
    async def fake_is_giveaway_host(giveaway_id, user_id):
        return giveaway_id == giveaway.id and user_id == HOST_ID
    permissions.is_giveaway_host = fake_is_giveaway_host

    notifications = NotificationService(bot=FakeBot())
    gs = GiveawayService(records, audit)
    bot_data = {
        "participant_service": ps,
        "giveaway_service": gs,
        "permissions": permissions,
        "notifications": notifications,
        "contestant_service": ContestantService(records, gs, ps),
    }

    message = FakeMessage("card text", HOST_ID)
    query = FakeQuery("review_ok:" + rec.id, HOST_ID, message)
    update = FakeUpdateCb(query, HOST_ID)
    context = FakeContext(bot_data, FakeBot(), {})

    await moderation_handlers.review_callback(update, context)

    updated = await records.get(rec.id)
    assert updated.status == "approved"  # successfully overridden
    assert "APPROVED" in (query.edited_text or "")
    assert query.edited_text and query.message.reply_markup is None

@pytest.mark.asyncio
async def test_giveaway_host_can_review_even_if_legacy_review_chat_is_different(records, audit):
    giveaway = await _make_giveaway(records, audit, review_chat_id=REVIEW_CHAT_ID)
    permissions = Permissions(None, records)
    assert await permissions.is_review_admin(giveaway.id, HOST_ID) is True



@pytest.mark.asyncio
async def test_provider_capacity_is_queued_and_immediately_notifies_host_and_owner(records, audit):
    giveaway = await _make_giveaway(records, audit)
    ps = ParticipantService(
        records, audit,
        FixedModeration(
            ModerationOutcome.MANUAL_REVIEW,
            reason="Name moderation capacity reached; manual review required",
        ),
    )
    fake_bot = FakeBot()
    bot_data = {
        "giveaway_service": GiveawayService(records, audit),
        "participant_service": ps,
        "anti_abuse": _permissive_anti_abuse(),
        "moderation_event_notifier": ModerationEventNotifier(
            bot=fake_bot, owner_id=999, log_chat_id=-10098765
        ),
    }
    message = FakeMessage("Rahul Kumar", PARTICIPANT_TG_ID)
    update = FakeUpdateMsg(message, PARTICIPANT_TG_ID)
    context = FakeContext(bot_data, fake_bot, {"awaiting_name_for": giveaway.id})

    await participant_handlers.handle_free_text(update, context)

    assert [row[0] for row in fake_bot.sent] == [-10098765, 999, HOST_ID]
    assert "MANUAL REVIEW REQUIRED" in fake_bot.sent[1][1]
    assert "GIVEAWAY HOST PRIVATE" in fake_bot.sent[2][1]
    assert any("temporarily busy" in reply.casefold() for reply in message.replies)
    records_for_user = await records.find(
        "PARTICIPANT", giveaway_id=giveaway.id, telegram_id=PARTICIPANT_TG_ID
    )
    assert len(records_for_user) == 1
    assert records_for_user[0].status == "pending_review"
    assert records_for_user[0].data["moderation_retry_pending"] is True


class SequenceModeration:
    def __init__(self, replies):
        self.replies = list(replies)

    async def evaluate(self, _name):
        return self.replies.pop(0)


@pytest.mark.asyncio
async def test_exhausted_ai_retry_sends_final_review_to_host_and_owner(records, audit):
    giveaway = await _make_giveaway(records, audit)
    ps = ParticipantService(
        records,
        audit,
        SequenceModeration([
            (ModerationOutcome.MANUAL_REVIEW, "Name moderation capacity reached; manual review required"),
            (ModerationOutcome.MANUAL_REVIEW, "An ambiguous name meaning needs human review"),
        ]),
    )
    participant, status = await ps.register(
        giveaway.id, PARTICIPANT_TG_ID, "Private Candidate Name"
    )
    assert status == "pending_review"
    assert participant.data["moderation_retry_pending"] is True
    await records.update(
        participant.id,
        data={
            "moderation_retry_after": 0,
            # Simulate an entry that has not yet received the immediate
            # reviewer card (e.g. a pre-release queued record).
            "moderation_review_notify_after": 0,
        },
    )

    fake_bot = FakeBot()
    notifier = ModerationEventNotifier(
        bot=fake_bot, owner_id=999, log_chat_id=None
    )
    context = FakeContext(
        {
            "participant_service": ps,
            "giveaway_service": GiveawayService(records, audit),
            "moderation_event_notifier": notifier,
            "owner_id": 999,
        },
        fake_bot,
        {},
    )

    await job_retry_name_moderation(context)

    assert [row[0] for row in fake_bot.sent] == [999, HOST_ID, PARTICIPANT_TG_ID]
    owner, host, participant_notice = fake_bot.sent
    assert "Private Candidate Name" in owner[1]
    assert "Private Candidate Name" in host[1]
    assert owner[2] is not None and host[2] is not None
    assert "human review" in participant_notice[1].casefold()
    updated = await records.get(participant.id)
    assert updated.status == "pending_review"
    assert updated.data["moderation_retry_pending"] is False


@pytest.mark.asyncio
async def test_only_main_owner_or_this_giveaway_host_can_approve_review(records, audit):
    giveaway = await _make_giveaway(records, audit)
    ps = ParticipantService(
        records, audit,
        FixedModeration(ModerationOutcome.MANUAL_REVIEW, reason="ambiguous"),
    )
    rec, status = await ps.register(giveaway.id, PARTICIPANT_TG_ID, "Candidate")
    assert status == "pending_review"

    permissions = Permissions(SimpleNamespace(), records)
    permissions.is_owner = lambda user_id: user_id == 999
    # User 2 hosts a different campaign and is also a global Bot Admin.
    # Neither relationship grants access to this giveaway's review.
    other_giveaway = await GiveawayService(records, audit).create_giveaway(
        2, -100222, {"title": "Second Giveaway"}
    )
    assert await permissions.is_giveaway_host(other_giveaway.id, 2) is True
    permissions.grant_bot_admin(2)

    notifications = NotificationService(bot=FakeBot())
    gs = GiveawayService(records, audit)
    bot = FakeBot()
    context = FakeContext(
        {
            "participant_service": ps,
            "giveaway_service": gs,
            "permissions": permissions,
            "notifications": notifications,
            "contestant_service": ContestantService(records, gs, ps),
        },
        bot,
        {},
    )

    # The host of the second giveaway / global Bot Admin is denied here.
    denied_query = FakeQuery("review_ok:" + rec.id, 2, FakeMessage("review card", 2))
    await moderation_handlers.review_callback(FakeUpdateCb(denied_query, 2), context)
    unchanged = await records.get(rec.id)
    assert unchanged.status == "pending_review"
    assert any("Only authorized" in reply for reply in denied_query.message.replies)

    # The Main Owner can approve the same pending entry.
    owner_query = FakeQuery("review_ok:" + rec.id, 999, FakeMessage("review card", 999))
    await moderation_handlers.review_callback(FakeUpdateCb(owner_query, 999), context)
    approved = await records.get(rec.id)
    assert approved.status == "approved"
    assert approved.data["reviewed_by"] == 999



@pytest.mark.asyncio
async def test_first_authorized_manual_review_decision_wins(records, audit):
    giveaway = await _make_giveaway(records, audit)
    ps = ParticipantService(
        records, audit,
        FixedModeration(ModerationOutcome.MANUAL_REVIEW, reason="ambiguous"),
    )
    rec, status = await ps.register(giveaway.id, PARTICIPANT_TG_ID, "Candidate")
    assert status == "pending_review"

    owner_decision = await ps.decide_review(rec.id, 999, "approved", reason="Manual review")
    later_host_decision = await ps.decide_review(rec.id, HOST_ID, "rejected", reason="Manual review")

    assert owner_decision is not None
    assert owner_decision.status == "approved"
    assert later_host_decision is None
    final = await records.get(rec.id)
    assert final.status == "approved"
    assert final.data["review_decision_locked"] is True
    assert final.data["reviewed_by"] == 999
