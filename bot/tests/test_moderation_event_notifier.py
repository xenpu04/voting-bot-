from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.moderation_event_notifier import ModerationEventNotifier


class FakeBot:
    def __init__(self):
        self.messages = []

    async def send_message(self, **kwargs):
        self.messages.append(kwargs)


@pytest.mark.asyncio
async def test_shared_alert_is_redacted_and_owner_receives_full_details():
    bot = FakeBot()
    notifier = ModerationEventNotifier(
        bot=bot, owner_id=12345, log_chat_id=-10098765, display_timezone="Asia/Kolkata"
    )
    user = SimpleNamespace(
        id=777001, first_name="Alex", last_name="Example", username="alex_example", language_code="en"
    )

    await notifier.notify_name_rejection(
        user=user, giveaway_id="gw-42", giveaway_title="Weekly Giveaway",
        category="Disallowed category", submitted_name="Sensitive submitted text", severity="SEVERE"
    )

    assert [message["chat_id"] for message in bot.messages] == [-10098765, 12345]
    shared = bot.messages[0]["text"]
    owner = bot.messages[1]["text"]
    assert "gw-42" in shared
    assert "••••7001" in shared
    assert "Sensitive submitted text" not in shared
    assert "Alex Example" not in shared
    assert "@alex_example" not in shared
    assert "777001" not in shared
    assert "https://t.me/alex_example" not in shared
    assert "Hidden · Main Owner only" in shared
    assert "Sensitive submitted text" in owner
    assert "Alex Example" in owner
    assert "@alex_example" in owner
    assert "777001" in owner
    assert "https://t.me/alex_example" in owner
    assert "Previous-name history" in owner
    assert "not banned or blocked" in owner


@pytest.mark.asyncio
async def test_owner_as_log_destination_receives_detailed_alert_once():
    bot = FakeBot()
    notifier = ModerationEventNotifier(bot=bot, owner_id=12345, log_chat_id=12345)
    user = SimpleNamespace(id=777002, first_name="User", last_name="", username=None, language_code=None)

    await notifier.notify_severe_name_rejection(
        user=user, giveaway_id="gw-99", giveaway_title="Test",
        category="High-risk category", submitted_name="Owner-only detail"
    )

    assert len(bot.messages) == 1
    assert bot.messages[0]["chat_id"] == 12345
    assert "tg://user?id=777002" in bot.messages[0]["text"]
    assert "Owner-only detail" in bot.messages[0]["text"]


@pytest.mark.asyncio
async def test_manual_rejection_does_not_leak_name_to_shared_chat():
    bot = FakeBot()
    notifier = ModerationEventNotifier(bot=bot, owner_id=12345, log_chat_id=-10098765)
    await notifier.notify_manual_name_rejection(
        telegram_id=991234, giveaway_id="gw-3", giveaway_title="Test", submitted_name="Private display name"
    )
    shared, owner = bot.messages
    assert "Private display name" not in shared["text"]
    assert "991234" not in shared["text"]
    assert "••••1234" in shared["text"]
    assert "Private display name" in owner["text"]
    assert "991234" in owner["text"]

@pytest.mark.asyncio
async def test_manual_review_notifies_owner_host_and_redacted_log_with_buttons():
    bot = FakeBot()
    notifier = ModerationEventNotifier(bot=bot, owner_id=12345, log_chat_id=-10098765)
    user = SimpleNamespace(
        id=777003, first_name="Candidate", last_name="Person",
        username="candidate_person", language_code="en"
    )

    await notifier.notify_name_manual_review(
        user=user,
        giveaway_id="gw-host-1",
        giveaway_title="Host Giveaway",
        submitted_name="Private Candidate",
        participant_id="participant-1",
        category="Ambiguous safety result",
        host_id=54321,
    )

    assert [row["chat_id"] for row in bot.messages] == [-10098765, 12345, 54321]
    shared, owner, host = bot.messages
    assert "Private Candidate" not in shared["text"]
    assert "777003" not in shared["text"]
    assert shared["reply_markup"] is None  # shared log is summary-only; no action buttons
    assert "Private Candidate" in owner["text"]
    assert "Private Candidate" in host["text"]
    assert "GIVEAWAY HOST PRIVATE" in host["text"]
    assert owner["reply_markup"] is not None
    assert host["reply_markup"] is not None
    assert owner["reply_markup"] == host["reply_markup"]


@pytest.mark.asyncio
async def test_manual_review_deduplicates_host_when_host_is_main_owner():
    bot = FakeBot()
    notifier = ModerationEventNotifier(bot=bot, owner_id=12345, log_chat_id=12345)
    user = SimpleNamespace(
        id=777004, first_name="Candidate", last_name="", username=None, language_code=None
    )

    await notifier.notify_name_manual_review(
        user=user,
        giveaway_id="gw-owner-host",
        giveaway_title="Owner Giveaway",
        submitted_name="Candidate Name",
        participant_id="participant-2",
        host_id=12345,
    )

    assert len(bot.messages) == 1
    assert bot.messages[0]["chat_id"] == 12345
    assert bot.messages[0]["reply_markup"] is not None


@pytest.mark.asyncio
async def test_manual_review_destinations_are_scoped_to_each_giveaway_host():
    bot = FakeBot()
    notifier = ModerationEventNotifier(bot=bot, owner_id=999, log_chat_id=None)
    user = SimpleNamespace(
        id=777005, first_name="Candidate", last_name="", username=None, language_code=None
    )

    await notifier.notify_name_manual_review(
        user=user,
        giveaway_id="giveaway-one",
        giveaway_title="First Giveaway",
        submitted_name="First Candidate",
        participant_id="participant-one",
        category="Ambiguous result",
        host_id=111,
    )
    await notifier.notify_name_manual_review(
        user=user,
        giveaway_id="giveaway-two",
        giveaway_title="Second Giveaway",
        submitted_name="Second Candidate",
        participant_id="participant-two",
        category="Ambiguous result",
        host_id=222,
    )

    assert [row["chat_id"] for row in bot.messages] == [999, 111, 999, 222]
    assert "First Giveaway" in bot.messages[0]["text"]
    assert "First Giveaway" in bot.messages[1]["text"]
    assert "Second Giveaway" in bot.messages[2]["text"]
    assert "Second Giveaway" in bot.messages[3]["text"]
    assert "Second Candidate" not in bot.messages[1]["text"]
    assert "First Candidate" not in bot.messages[3]["text"]


@pytest.mark.asyncio
async def test_manual_review_notifier_returns_delivered_reviewers_and_skips_them_on_retry():
    bot = FakeBot()
    notifier = ModerationEventNotifier(bot=bot, owner_id=12345, log_chat_id=-10098765)
    user = SimpleNamespace(
        id=777006, first_name="Candidate", last_name="", username=None, language_code=None
    )

    delivered = await notifier.notify_name_manual_review(
        user=user,
        giveaway_id="gw-retry",
        giveaway_title="Retry Giveaway",
        submitted_name="Candidate",
        participant_id="participant-retry",
        host_id=54321,
    )
    assert delivered == [12345, 54321]
    assert [item["chat_id"] for item in bot.messages] == [-10098765, 12345, 54321]

    retry_delivered = await notifier.notify_name_manual_review(
        user=user,
        giveaway_id="gw-retry",
        giveaway_title="Retry Giveaway",
        submitted_name="Candidate",
        participant_id="participant-retry",
        host_id=54321,
        skip_chat_ids={12345},
        include_log=False,
    )
    assert retry_delivered == [54321]
    assert [item["chat_id"] for item in bot.messages] == [-10098765, 12345, 54321, 54321]
