from __future__ import annotations

from types import SimpleNamespace

import pytest

from handlers.chat_tracking import track_my_chat_member


class FakeCreatorSync:
    def __init__(self):
        self.records = []

    async def enqueue_tracked_chat(self, record):
        self.records.append(record)


def make_update(chat_id, chat_type, old_status, new_status, **permissions):
    chat = SimpleNamespace(id=chat_id, type=chat_type, title="Observed Test Chat", username="observed_test")
    old = SimpleNamespace(status=old_status)
    new = SimpleNamespace(status=new_status, **permissions)
    actor = SimpleNamespace(id=10001)
    event = SimpleNamespace(chat=chat, old_chat_member=old, new_chat_member=new, from_user=actor)
    return SimpleNamespace(my_chat_member=event, effective_user=actor)


@pytest.mark.asyncio
async def test_added_chat_is_saved_and_projected(records, fake_bot):
    async def member_count(chat_id):
        assert chat_id == -10090001
        return 345
    fake_bot.get_chat_member_count = member_count
    sync = FakeCreatorSync()
    context = SimpleNamespace(bot=fake_bot, bot_data={"records": records, "creator_sync": sync, "owner_id": 55555})

    update = make_update(
        -10090001, "supergroup", "left", "administrator",
        can_manage_chat=True, can_invite_users=True, can_pin_messages=True,
    )
    await track_my_chat_member(update, context)

    rec = await records.find_one("TRACKED_CHAT", chat_id="-10090001")
    assert rec is not None
    assert rec.status == "active"
    assert rec.data["bot_is_admin"] is True
    assert rec.data["member_count"] == 345
    assert rec.data["permissions"]["can_invite_users"] is True
    assert len(sync.records) == 1
    assert sync.records[0].id == rec.id


@pytest.mark.asyncio
async def test_lost_admin_rights_updates_record_and_alerts_owner(records, fake_bot):
    async def member_count(chat_id):
        return 77
    fake_bot.get_chat_member_count = member_count
    existing, _ = await records.save_if_unique(
        "TRACKED_CHAT", {"chat_id": "-10090002"},
        {"chat_id": "-10090002", "title": "Observed Test Chat", "chat_type": "group", "bot_status": "administrator", "bot_is_present": True, "bot_is_admin": True, "permissions": {"can_manage_chat": True}},
        status="active",
    )
    sync = FakeCreatorSync()
    context = SimpleNamespace(bot=fake_bot, bot_data={"records": records, "creator_sync": sync, "owner_id": 55555})

    update = make_update(-10090002, "group", "administrator", "member")
    await track_my_chat_member(update, context)

    refreshed = await records.get(existing.id)
    assert refreshed.data["bot_is_admin"] is False
    assert refreshed.status == "active"
    assert sync.records
    assert any("BOT ADMIN RIGHTS LOST" in message for _chat_id, message in fake_bot.sent)


@pytest.mark.asyncio
async def test_removed_chat_is_marked_removed_and_owner_is_alerted(records, fake_bot):
    existing, _ = await records.save_if_unique(
        "TRACKED_CHAT", {"chat_id": "-10090003"},
        {"chat_id": "-10090003", "title": "Removed Test Chat", "chat_type": "channel", "bot_status": "administrator", "bot_is_present": True, "bot_is_admin": True, "permissions": {}},
        status="active",
    )
    sync = FakeCreatorSync()
    context = SimpleNamespace(bot=fake_bot, bot_data={"records": records, "creator_sync": sync, "owner_id": 55555})

    update = make_update(-10090003, "channel", "administrator", "kicked")
    await track_my_chat_member(update, context)

    refreshed = await records.get(existing.id)
    assert refreshed.status == "removed"
    assert refreshed.data["bot_is_present"] is False
    assert any("BOT REMOVED FROM CHAT" in message for _chat_id, message in fake_bot.sent)



class FakeContestantService:
    def __init__(self):
        self.refreshed = []

    async def refresh_card(self, bot, participant_id):
        self.refreshed.append(participant_id)


def make_member_update(chat_id, voter_id, old_status, new_status):
    chat = SimpleNamespace(id=chat_id, type="channel", title="Giveaway Voting Channel")
    old_member = SimpleNamespace(status=old_status, is_member=old_status == "restricted")
    new_member = SimpleNamespace(
        status=new_status,
        is_member=new_status == "restricted",
        user=SimpleNamespace(id=voter_id),
    )
    event = SimpleNamespace(chat=chat, old_chat_member=old_member, new_chat_member=new_member)
    return SimpleNamespace(chat_member=event)


@pytest.mark.asyncio
async def test_voter_leave_deducts_vote_and_rejoin_restores_for_any_host_tier(records, audit, fake_bot):
    from handlers.chat_tracking import track_chat_member
    from services.giveaway_service import GiveawayService
    from services.membership_service import MembershipService
    from services.notification_service import NotificationService
    from services.vote_service import VoteService

    voting_channel_id = -10090101
    voter_id = 55501
    contestant_id = 77701

    await records.save(
        "GIVEAWAY",
        {
            "state": "ACTIVE",
            "channel_id": voting_channel_id,
            "required_channels": [],
            "title": "Membership Test",
            "host_id": 12345,
            "multi_vote_enabled": True,
        },
        record_id="giveaway-membership-test",
        status="ACTIVE",
    )
    participant = await records.save(
        "PARTICIPANT",
        {
            "giveaway_id": "giveaway-membership-test",
            "telegram_id": contestant_id,
            "votes": 0,
            "name": "Contestant",
        },
        status="approved",
    )
    second_contestant = await records.save(
        "PARTICIPANT",
        {
            "giveaway_id": "giveaway-membership-test",
            "telegram_id": contestant_id + 1,
            "votes": 0,
            "name": "Second Contestant",
        },
        status="approved",
    )
    vote_service = VoteService(records, audit)
    vote = await vote_service.cast_vote(
        "giveaway-membership-test", participant.id, voter_id=voter_id, voter_name="Voter"
    )
    second_vote = await vote_service.cast_vote(
        "giveaway-membership-test", second_contestant.id, voter_id=voter_id, voter_name="Voter"
    )
    assert (await records.get(participant.id)).data["votes"] == 1
    assert (await records.get(second_contestant.id)).data["votes"] == 1

    current_membership = {"voting_channel": "left"}

    async def get_chat_member(chat_id, user_id):
        status = current_membership["voting_channel"] if str(chat_id) == str(voting_channel_id) else "member"
        return SimpleNamespace(status=status, is_member=status == "restricted")

    fake_bot.get_chat_member = get_chat_member
    contestant_service = FakeContestantService()
    context = SimpleNamespace(
        bot=fake_bot,
        bot_data={
            "vote_service": vote_service,
            "giveaway_service": GiveawayService(records, audit),
            "membership_service": MembershipService(fake_bot),
            "notifications": NotificationService(fake_bot),
            "contestant_service": contestant_service,
        },
    )

    await track_chat_member(
        make_member_update(voting_channel_id, voter_id, "member", "left"), context
    )
    deducted = await records.get(vote.id)
    assert deducted.status == "deducted"
    assert (await records.get(participant.id)).data["votes"] == 0
    assert (await records.get(second_contestant.id)).data["votes"] == 0
    assert contestant_service.refreshed == [participant.id, second_contestant.id]

    # Repeated leave notifications / polling are idempotent.
    await track_chat_member(
        make_member_update(voting_channel_id, voter_id, "member", "left"), context
    )
    assert (await records.get(participant.id)).data["votes"] == 0
    assert (await records.get(second_contestant.id)).data["votes"] == 0

    current_membership["voting_channel"] = "member"
    await track_chat_member(
        make_member_update(voting_channel_id, voter_id, "left", "member"), context
    )
    restored = await records.get(vote.id)
    assert restored.status == "valid"
    assert (await records.get(participant.id)).data["votes"] == 1
    assert (await records.get(second_contestant.id)).data["votes"] == 1
    assert (await records.get(second_vote.id)).status == "valid"
    assert contestant_service.refreshed == [
        participant.id, second_contestant.id, participant.id, second_contestant.id
    ]
    assert any("Vote deducted" in message for _chat_id, message in fake_bot.sent)
    assert any("Vote restored" in message for _chat_id, message in fake_bot.sent)
