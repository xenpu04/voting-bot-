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
