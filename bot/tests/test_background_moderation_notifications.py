from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.background_tasks import _retry_pending_name_review_notifications


class FakeRecords:
    def __init__(self, participant):
        self.participant = participant

    async def list(self, record_type, status=None):
        assert record_type == "PARTICIPANT"
        assert status == "pending_review"
        return [self.participant]

    async def update(self, record_id, data):
        assert record_id == self.participant.id
        self.participant.data.update(data)
        return self.participant


class FakeNotifier:
    owner_id = 100

    def __init__(self):
        self.calls = []

    async def notify_name_manual_review(self, **kwargs):
        self.calls.append({**kwargs, "skip_chat_ids": set(kwargs.get("skip_chat_ids", set()))})
        return [100, 200]


@pytest.mark.asyncio
async def test_legacy_ai_queued_entry_without_delivery_fields_gets_owner_and_host_notification():
    participant = SimpleNamespace(
        id="legacy-participant",
        data={
            "giveaway_id": "legacy-giveaway",
            "telegram_id": 300,
            "name": "Reserve",
            "moderation_detail": "Name moderation capacity reached",
            "moderation_retry_pending": True,
            # No moderation_review_notification_pending/notified_to fields:
            # this reproduces a queue record created before the new release.
        },
    )
    records = FakeRecords(participant)
    notifier = FakeNotifier()
    giveaway = SimpleNamespace(data={"host_id": 200, "title": "Legacy Giveaway"})

    async def get_giveaway(giveaway_id):
        assert giveaway_id == "legacy-giveaway"
        return giveaway

    context = SimpleNamespace(
        bot_data={
            "participant_service": SimpleNamespace(records=records),
            "moderation_event_notifier": notifier,
            "giveaway_service": SimpleNamespace(get=get_giveaway),
        }
    )

    await _retry_pending_name_review_notifications(context)

    assert len(notifier.calls) == 1
    assert notifier.calls[0]["host_id"] == 200
    assert notifier.calls[0]["skip_chat_ids"] == set()
    assert notifier.calls[0]["include_log"] is False
    assert participant.data["moderation_review_notified_to"] == [100, 200]
    assert participant.data["moderation_review_notification_pending"] is False
