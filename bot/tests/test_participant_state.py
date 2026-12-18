"""
tests/test_participant_state.py
BUG 4 from the audit: a REJECTED participant used to be told "You have
already joined the giveaway." because already_registered() matched ANY
existing record for that user regardless of status. Confirms:
  - REJECTED never counts as already-joined
  - PENDING and APPROVED correctly DO block re-entry
  - resubmission after rejection actually works and goes through
    moderation again
"""
from __future__ import annotations
import pytest
from services.participant_service import ParticipantService
from services.moderation_pipeline import ModerationOutcome


class FixedModeration:
    def __init__(self, outcome, reason="test"):
        self.outcome = outcome
        self.reason = reason

    async def evaluate(self, name):
        return self.outcome, self.reason


GIVEAWAY_ID = "g1"
USER_ID = 42


@pytest.mark.asyncio
async def test_rejected_participant_is_not_already_registered(records, audit):
    ps = ParticipantService(records, audit, FixedModeration(ModerationOutcome.REJECT, "bad name"))
    rec, status = await ps.register(GIVEAWAY_ID, USER_ID, "BadName")
    assert status == "rejected"

    # This is the exact bug: REJECTED must not be treated as "joined".
    assert await ps.already_registered(GIVEAWAY_ID, USER_ID) is False
    assert await ps.get_active_entry(GIVEAWAY_ID, USER_ID) is None


@pytest.mark.asyncio
async def test_rejected_participant_can_resubmit_and_get_approved(records, audit):
    ps = ParticipantService(records, audit, FixedModeration(ModerationOutcome.REJECT, "bad name"))
    rec1, status1 = await ps.register(GIVEAWAY_ID, USER_ID, "BadName")
    assert status1 == "rejected"

    ps.moderation = FixedModeration(ModerationOutcome.APPROVE)  # user tries again with a clean name
    rec2, status2 = await ps.register(GIVEAWAY_ID, USER_ID, "CleanName")
    assert status2 == "approved"
    assert rec2.id != rec1.id  # a new entry, the old rejected one is untouched
    assert (await records.get(rec1.id)).status == "rejected"


@pytest.mark.asyncio
async def test_pending_participant_is_blocked_from_reentry(records, audit):
    ps = ParticipantService(records, audit, FixedModeration(ModerationOutcome.MANUAL_REVIEW, "needs human review"))
    rec, status = await ps.register(GIVEAWAY_ID, USER_ID, "MaybeName")
    assert status == "pending_review"

    assert await ps.already_registered(GIVEAWAY_ID, USER_ID) is True
    active = await ps.get_active_entry(GIVEAWAY_ID, USER_ID)
    assert active is not None and active.id == rec.id


@pytest.mark.asyncio
async def test_approved_participant_is_blocked_from_reentry(records, audit):
    ps = ParticipantService(records, audit, FixedModeration(ModerationOutcome.APPROVE))
    rec, status = await ps.register(GIVEAWAY_ID, USER_ID, "GoodName")
    assert status == "approved"

    assert await ps.already_registered(GIVEAWAY_ID, USER_ID) is True
    rec2, status2 = await ps.register(GIVEAWAY_ID, USER_ID, "GoodName")
    assert rec2 is None and status2 == "already_registered"


@pytest.mark.asyncio
async def test_latest_entry_reflects_most_recent_rejection_reason(records, audit):
    ps = ParticipantService(records, audit, FixedModeration(ModerationOutcome.REJECT, "first reason"))
    await ps.register(GIVEAWAY_ID, USER_ID, "Name1")

    latest = await ps.latest_entry(GIVEAWAY_ID, USER_ID)
    assert latest.status == "rejected"
    assert latest.data.get("moderation_reason") == "This name contains language that is not allowed."
    assert "first reason" not in latest.data.get("moderation_reason", "")



class SequenceModeration:
    def __init__(self, replies):
        self.replies = list(replies)

    async def evaluate(self, name):
        if self.replies:
            return self.replies.pop(0)
        return ModerationOutcome.MANUAL_REVIEW, "AI request failed"


@pytest.mark.asyncio
async def test_provider_capacity_hold_is_rechecked_and_normal_name_auto_approved(records, audit):
    moderation = SequenceModeration([
        (ModerationOutcome.MANUAL_REVIEW, "Name moderation capacity reached; manual review required"),
        (ModerationOutcome.APPROVE, "No disallowed display-name signal detected"),
    ])
    ps = ParticipantService(records, audit, moderation)

    record, status = await ps.register(GIVEAWAY_ID, USER_ID, "Rahul")

    assert status == "pending_review"
    assert record.data["moderation_retry_pending"] is True
    assert record.data["moderation_retry_input"] == "Rahul"

    due_at = record.data["moderation_retry_after"] + 1
    results = await ps.retry_capacity_limited_reviews(now=due_at)

    assert len(results) == 1
    updated, final_status = results[0]
    assert final_status == "approved"
    assert updated.status == "approved"
    assert updated.data["moderation_retry_pending"] is False
    assert updated.data["moderation_retry_input"] == ""
    assert updated.data["moderation_reason"] == "Name approved after automatic re-check."


@pytest.mark.asyncio
async def test_genuinely_ambiguous_name_remains_in_human_review(records, audit):
    ps = ParticipantService(
        records,
        audit,
        FixedModeration(ModerationOutcome.MANUAL_REVIEW, "An ambiguous term needs human review"),
    )
    record, status = await ps.register(GIVEAWAY_ID, USER_ID, "AmbiguousName")

    assert status == "pending_review"
    assert record.data["moderation_retry_pending"] is False
    assert record.data["moderation_retry_input"] == ""
    assert await ps.retry_capacity_limited_reviews(now=record.created_at + 9999) == []
    assert (await records.get(record.id)).status == "pending_review"


@pytest.mark.asyncio
async def test_manual_review_decision_wins_over_deferred_automatic_retry(records, audit):
    moderation = SequenceModeration([
        (ModerationOutcome.MANUAL_REVIEW, "Groq moderation quota cooldown; manual review required"),
        (ModerationOutcome.APPROVE, "No disallowed display-name signal detected"),
    ])
    ps = ParticipantService(records, audit, moderation)
    record, status = await ps.register(GIVEAWAY_ID, USER_ID, "SafeDisplayName")
    assert status == "pending_review"

    manual = await ps.decide_review(record.id, reviewer_id=9001, decision="rejected", reason="Reviewed")
    assert manual.status == "rejected"
    assert manual.data["moderation_retry_pending"] is False
    assert manual.data["moderation_retry_input"] == ""

    results = await ps.retry_capacity_limited_reviews(now=record.data["moderation_retry_after"] + 1)
    assert results == []
    assert (await records.get(record.id)).status == "rejected"


@pytest.mark.asyncio
async def test_missing_ai_configuration_keeps_entry_retryable_until_key_is_added(records, audit):
    moderation = SequenceModeration([
        (ModerationOutcome.MANUAL_REVIEW, "AI moderation not configured"),
        (ModerationOutcome.MANUAL_REVIEW, "AI moderation not configured"),
        (ModerationOutcome.MANUAL_REVIEW, "AI moderation not configured"),
        (ModerationOutcome.APPROVE, "No disallowed display-name signal detected"),
    ])
    ps = ParticipantService(records, audit, moderation)

    record, status = await ps.register(GIVEAWAY_ID, USER_ID, "Rahul Kumar")
    assert status == "pending_review"
    assert record.data["moderation_retry_pending"] is True

    # The absent-key condition remains retryable beyond the ordinary
    # transient retry budget; a later configured provider can clear it.
    first = await ps.retry_capacity_limited_reviews(
        now=record.data["moderation_retry_after"] + 1
    )
    assert first == []
    still_pending = await records.get(record.id)
    assert still_pending.status == "pending_review"
    assert still_pending.data["moderation_retry_pending"] is True
    assert still_pending.data["moderation_retry_attempts"] == 1

    second = await ps.retry_capacity_limited_reviews(
        now=still_pending.data["moderation_retry_after"] + 1
    )
    assert second == []
    still_pending = await records.get(record.id)
    assert still_pending.data["moderation_retry_pending"] is True

    final = await ps.retry_capacity_limited_reviews(
        now=still_pending.data["moderation_retry_after"] + 1
    )
    assert len(final) == 1
    updated, final_status = final[0]
    assert final_status == "approved"
    assert updated.status == "approved"
    assert updated.data["moderation_retry_pending"] is False


@pytest.mark.asyncio
async def test_ai_quota_capacity_stays_queued_without_human_review_after_many_retries(records, audit):
    replies = [
        (ModerationOutcome.MANUAL_REVIEW, "Groq moderation quota cooldown; manual review required")
        for _ in range(16)
    ]
    ps = ParticipantService(records, audit, SequenceModeration(replies))
    record, status = await ps.register(GIVEAWAY_ID, USER_ID, "Rahul Kumar")
    assert status == "pending_review"
    assert record.data["moderation_retry_pending"] is True

    current = record
    for _ in range(15):
        due_at = current.data["moderation_retry_after"] + 1
        result = await ps.retry_capacity_limited_reviews(now=due_at)
        assert result == []
        current = await records.get(record.id)
        assert current.status == "pending_review"
        assert current.data["moderation_retry_pending"] is True
        assert current.data["moderation_retry_input"]

    assert current.data["moderation_retry_attempts"] == 15


@pytest.mark.asyncio
async def test_ai_ambiguous_after_capacity_retry_escalates_to_human_review(records, audit):
    moderation = SequenceModeration([
        (ModerationOutcome.MANUAL_REVIEW, "Name moderation capacity reached; manual review required"),
        (ModerationOutcome.MANUAL_REVIEW, "An ambiguous name meaning needs review"),
    ])
    ps = ParticipantService(records, audit, moderation)
    record, status = await ps.register(GIVEAWAY_ID, USER_ID, "Aarav Kumar")
    assert status == "pending_review"
    assert record.data["moderation_retry_pending"] is True

    result = await ps.retry_capacity_limited_reviews(
        now=record.data["moderation_retry_after"] + 1
    )
    assert len(result) == 1
    updated, review_status = result[0]
    assert review_status == "manual_review"
    assert updated.status == "pending_review"
    assert updated.data["moderation_retry_pending"] is False
    assert updated.data["moderation_retry_input"] == ""
