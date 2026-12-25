from __future__ import annotations

import pytest

from services.giveaway_service import GiveawayService


@pytest.mark.asyncio
async def test_repairs_only_unique_exact_host_and_channel_match(records, audit):
    host_id = 2098206493
    channel_id = -1002860574923
    channel_record = await records.save(
        "GIVEAWAY_HOST_CHANNEL",
        {"owner_id": host_id, "chat_id": channel_id, "title": "Arthur Channel"},
        status="active",
    )
    campaign = await records.save(
        "GIVEAWAY",
        {
            "host_id": host_id,
            "channel_id": channel_id,
            "state": "ACTIVE",
            "title": "Legacy Arthur Giveaway",
        },
        status="ACTIVE",
        record_id="giveaway_legacy_arthur",
    )
    participant = await records.save(
        "PARTICIPANT",
        {"giveaway_id": campaign.id, "telegram_id": 1234, "votes": 7, "name": "Contestant"},
        status="approved",
    )
    vote = await records.save(
        "VOTE",
        {"giveaway_id": campaign.id, "participant_id": participant.id, "voter_id": 4321},
        status="valid",
    )

    service = GiveawayService(records, audit)
    result = await service.repair_missing_host_channel_links(actor_id=777)

    refreshed = await records.get(campaign.id)
    assert len(result["repaired"]) == 1
    assert result["repaired"][0]["channel_record_id"] == channel_record.id
    assert refreshed.data["hosting_channel_record_id"] == channel_record.id
    assert refreshed.data["channel_owner_id"] == host_id
    assert refreshed.data["state"] == "ACTIVE"
    assert (await records.get(participant.id)).data["votes"] == 7
    assert (await records.get(vote.id)).status == "valid"


@pytest.mark.asyncio
async def test_does_not_guess_when_record_missing_or_wrong_owner(records, audit):
    service = GiveawayService(records, audit)
    await records.save(
        "GIVEAWAY",
        {"host_id": 88, "channel_id": "@growxchannel", "state": "ACTIVE", "title": "Legacy Onco"},
        status="ACTIVE",
        record_id="giveaway_legacy_unknown",
    )
    await records.save(
        "GIVEAWAY_HOST_CHANNEL",
        {"owner_id": 99, "chat_id": -100123, "title": "Owned by another host"},
        status="active",
    )
    await records.save(
        "GIVEAWAY",
        {"host_id": 88, "channel_id": -100123, "state": "ACTIVE", "title": "Wrong owner"},
        status="ACTIVE",
        record_id="giveaway_legacy_wrong_owner",
    )

    result = await service.repair_missing_host_channel_links(actor_id=777)

    assert result["repaired"] == []
    assert len(result["unresolved"]) == 2
    assert (await records.get("giveaway_legacy_unknown")).data.get("hosting_channel_record_id") is None
    assert (await records.get("giveaway_legacy_wrong_owner")).data.get("hosting_channel_record_id") is None


@pytest.mark.asyncio
async def test_skips_ambiguous_exact_matches(records, audit):
    service = GiveawayService(records, audit)
    for idx in range(2):
        await records.save(
            "GIVEAWAY_HOST_CHANNEL",
            {"owner_id": 77, "chat_id": -100777, "title": f"Duplicate {idx}"},
            status="active",
            record_id=f"host_channel_duplicate_{idx}",
        )
    await records.save(
        "GIVEAWAY",
        {"host_id": 77, "channel_id": -100777, "state": "ACTIVE"},
        status="ACTIVE",
        record_id="giveaway_ambiguous",
    )

    result = await service.repair_missing_host_channel_links(actor_id=777)

    assert result["repaired"] == []
    assert result["unresolved"] == [{
        "giveaway_id": "giveaway_ambiguous",
        "reason": "ambiguous_exact_match",
        "matches": 2,
    }]


@pytest.mark.asyncio
async def test_normalizes_verified_username_and_keeps_duplicate_channel_visible(records, audit):
    host_id = 88
    channel_id = -100999
    channel_record = await records.save(
        "GIVEAWAY_HOST_CHANNEL",
        {"owner_id": host_id, "chat_id": channel_id, "title": "GrowX"},
        status="active",
    )
    first = await records.save(
        "GIVEAWAY",
        {"host_id": host_id, "channel_id": "@growxchannel", "state": "ACTIVE"},
        status="ACTIVE",
        record_id="giveaway_alias_owner",
    )
    second = await records.save(
        "GIVEAWAY",
        {"host_id": 99, "channel_id": "@growxchannel", "state": "ACTIVE"},
        status="ACTIVE",
        record_id="giveaway_alias_other_host",
    )

    class Verifier:
        async def verify_for_host(self, record_id, requester_id):
            assert record_id == channel_record.id
            assert requester_id == host_id
            return channel_record

    service = GiveawayService(records, audit)
    result = await service.repair_missing_host_channel_links(
        actor_id=777,
        resolved_channel_ids={"@growxchannel": channel_id},
        host_channel_service=Verifier(),
    )

    first_after = await records.get(first.id)
    second_after = await records.get(second.id)
    overlaps = await service.active_channel_conflicts()

    assert len(result["normalized"]) == 2
    assert len(result["repaired"]) == 1
    assert first_after.data["channel_id"] == channel_id
    assert first_after.data["hosting_channel_record_id"] == channel_record.id
    assert second_after.data["channel_id"] == channel_id
    assert second_after.data.get("hosting_channel_record_id") is None
    assert channel_id.__str__() in overlaps
    assert {item.id for item in overlaps[str(channel_id)]} == {first.id, second.id}


@pytest.mark.asyncio
async def test_skips_host_channel_record_when_live_permissions_fail(records, audit):
    host_id = 123
    channel_id = -100123
    channel_record = await records.save(
        "GIVEAWAY_HOST_CHANNEL",
        {"owner_id": host_id, "chat_id": channel_id},
        status="active",
    )
    campaign = await records.save(
        "GIVEAWAY",
        {"host_id": host_id, "channel_id": channel_id, "state": "ACTIVE"},
        status="ACTIVE",
        record_id="giveaway_permission_unverified",
    )

    class DenyVerifier:
        async def verify_for_host(self, record_id, requester_id):
            raise RuntimeError("Telegram permissions not sufficient")

    service = GiveawayService(records, audit)
    result = await service.repair_missing_host_channel_links(
        actor_id=777,
        host_channel_service=DenyVerifier(),
    )

    current = await records.get(campaign.id)
    assert result["repaired"] == []
    assert result["unresolved"][0]["reason"] == "live_host_or_bot_permissions_unverified"
    assert current.data.get("hosting_channel_record_id") is None
