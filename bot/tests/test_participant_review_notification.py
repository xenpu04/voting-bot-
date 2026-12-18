from __future__ import annotations

from types import SimpleNamespace

import pytest

from handlers.participant import handle_free_text


class FakeMessage:
    def __init__(self, text="reserve"):
        self.text = text
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        return SimpleNamespace(delete=self._delete)

    async def _delete(self):
        return None


class FakeRecords:
    def __init__(self):
        self.updates = []

    async def update(self, record_id, data):
        self.updates.append((record_id, data))
        return SimpleNamespace(id=record_id, data=data)


class FakeParticipantService:
    def __init__(self, participant):
        self.participant = participant
        self.records = FakeRecords()

    async def register(self, *args, **kwargs):
        return self.participant, "pending_review"


class FakeNotifier:
    owner_id = 100

    def __init__(self, delivered):
        self.delivered = delivered
        self.calls = []

    async def notify_name_manual_review(self, **kwargs):
        self.calls.append(kwargs)
        return self.delivered


class FakeAntiAbuse:
    def allow_registration(self, user_id):
        return True


@pytest.mark.asyncio
async def test_ai_capacity_queue_still_sends_owner_and_host_review_cards():
    participant = SimpleNamespace(
        id="participant-1",
        data={
            "moderation_detail": "Name moderation capacity reached; manual review required",
            "moderation_retry_pending": True,
        },
    )
    participant_service = FakeParticipantService(participant)
    notifier = FakeNotifier([100, 200])
    message = FakeMessage()
    user = SimpleNamespace(
        id=300,
        first_name="Test",
        last_name="Participant",
        full_name="Test Participant",
        username="test_participant",
        language_code="en",
    )
    giveaway = SimpleNamespace(data={"title": "Test Giveaway", "host_id": 200})
    async def get_giveaway(_giveaway_id):
        return giveaway

    context = SimpleNamespace(
        user_data={"awaiting_name_for": "giveaway-1"},
        bot_data={
            "anti_abuse": FakeAntiAbuse(),
            "participant_service": participant_service,
            "giveaway_service": SimpleNamespace(get=get_giveaway),
            "moderation_event_notifier": notifier,
        },
    )
    update = SimpleNamespace(
        message=message,
        effective_user=user,
        callback_query=None,
    )

    await handle_free_text(update, context)

    assert len(notifier.calls) == 1
    assert notifier.calls[0]["host_id"] == 200
    assert "review card" in message.replies[-1].lower()
    assert "retrying the ai check" in message.replies[-1].lower()
    assert participant_service.records.updates[-1][0] == participant.id
    assert participant_service.records.updates[-1][1]["moderation_review_notification_pending"] is False


@pytest.mark.asyncio
async def test_ai_capacity_queue_does_not_claim_reviewers_notified_when_host_dm_fails():
    participant = SimpleNamespace(
        id="participant-2",
        data={
            "moderation_detail": "Name moderation capacity reached; manual review required",
            "moderation_retry_pending": True,
        },
    )
    participant_service = FakeParticipantService(participant)
    notifier = FakeNotifier([100])  # Owner received it; Host DM did not.
    message = FakeMessage()
    user = SimpleNamespace(
        id=301,
        first_name="Test",
        last_name="Participant",
        full_name="Test Participant",
        username="test_participant",
        language_code="en",
    )
    giveaway = SimpleNamespace(data={"title": "Test Giveaway", "host_id": 200})

    async def get_giveaway(_giveaway_id):
        return giveaway

    context = SimpleNamespace(
        user_data={"awaiting_name_for": "giveaway-1"},
        bot_data={
            "anti_abuse": FakeAntiAbuse(),
            "participant_service": participant_service,
            "giveaway_service": SimpleNamespace(get=get_giveaway),
            "moderation_event_notifier": notifier,
        },
    )
    update = SimpleNamespace(message=message, effective_user=user, callback_query=None)

    await handle_free_text(update, context)

    assert "retry delivery" in message.replies[-1].lower()
    assert participant_service.records.updates[-1][1]["moderation_review_notification_pending"] is True
    assert participant_service.records.updates[-1][1]["moderation_review_notified_to"] == [100]
