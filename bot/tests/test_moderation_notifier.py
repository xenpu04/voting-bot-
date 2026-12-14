from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.moderation_event_notifier import ModerationEventNotifier


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)


@pytest.mark.asyncio
async def test_manual_review_owner_and_shared_cards_have_action_buttons():
    bot = FakeBot()
    notifier = ModerationEventNotifier(bot, owner_id=1001, log_chat_id=-10022, display_timezone="UTC")
    user = SimpleNamespace(id=7788, first_name="Review", last_name="Tester", username="review_tester", language_code="en")

    await notifier.notify_name_manual_review(
        user=user,
        giveaway_id="gw-test",
        giveaway_title="Test Campaign",
        submitted_name="My submitted name",
        participant_id="participant-test",
    )

    assert len(bot.sent) == 2
    shared, owner = bot.sent
    assert shared["chat_id"] == -10022
    assert "My submitted name" not in shared["text"]
    assert owner["chat_id"] == 1001
    assert "My submitted name" in owner["text"]
    for sent in bot.sent:
        markup = sent["reply_markup"]
        labels = [button.text for row in markup.inline_keyboard for button in row]
        from utils.small_caps import sc
        assert labels == [f"✅ {sc('Approve')}", f"❌ {sc('Reject')}"]
