from __future__ import annotations

import json

import pytest

from storage.models import Record


@pytest.mark.asyncio
async def test_bulk_merge_adds_missing_records_and_updates_newer_non_live_records(records, storage, tmp_path):
    current = await records.save(
        "USER",
        {"telegram_id": 1001, "display_name": "Current"},
        record_id="user-current",
        status="active",
    )

    newer_user = Record(
        type="USER",
        id=current.id,
        version=2,
        status="active",
        data={"telegram_id": 1001, "display_name": "Recovered newer"},
        created_at=current.created_at,
        updated_at=current.updated_at + 10,
    )
    added_user = Record(
        type="USER",
        id="user-legacy-only",
        version=1,
        status="active",
        data={"telegram_id": 1002, "display_name": "Legacy only"},
    )

    result = await storage.merge_snapshot_records({
        newer_user.id: newer_user.to_wire(),
        added_user.id: added_user.to_wire(),
    })

    assert result["added"] == 1
    assert result["updated"] == 1
    assert result["source_records"] == 2
    assert result["preserved_snapshot"]
    assert (await records.get(current.id)).data["display_name"] == "Recovered newer"
    assert (await records.get(added_user.id)).data["telegram_id"] == 1002

    from pathlib import Path
    preserved = json.loads(Path(result["preserved_snapshot"]).read_text(encoding="utf-8"))
    assert current.id in preserved["records"]


@pytest.mark.asyncio
async def test_bulk_merge_protects_active_giveaway_and_existing_children(records, storage):
    giveaway = await records.save(
        "GIVEAWAY",
        {"state": "ACTIVE", "title": "Live campaign"},
        record_id="live-giveaway",
        status="ACTIVE",
    )
    participant = await records.save(
        "PARTICIPANT",
        {"giveaway_id": giveaway.id, "telegram_id": 2001, "votes": 4},
        record_id="live-participant",
        status="approved",
    )
    vote = await records.save(
        "VOTE",
        {"giveaway_id": giveaway.id, "participant_id": participant.id, "voter_id": 3001},
        record_id="live-vote",
        status="valid",
    )

    old_giveaway = Record(
        type="GIVEAWAY",
        id=giveaway.id,
        version=99,
        status="ENDED",
        data={"state": "ENDED", "title": "Old copy"},
        created_at=giveaway.created_at,
        updated_at=giveaway.updated_at + 999,
    )
    old_participant = Record(
        type="PARTICIPANT",
        id=participant.id,
        version=99,
        status="approved",
        data={"giveaway_id": giveaway.id, "telegram_id": 2001, "votes": 999},
        created_at=participant.created_at,
        updated_at=participant.updated_at + 999,
    )
    old_vote = Record(
        type="VOTE",
        id=vote.id,
        version=99,
        status="deducted",
        data={"giveaway_id": giveaway.id, "participant_id": participant.id, "voter_id": 3001},
        created_at=vote.created_at,
        updated_at=vote.updated_at + 999,
    )
    missing_participant = Record(
        type="PARTICIPANT",
        id="legacy-participant",
        version=1,
        status="approved",
        data={"giveaway_id": giveaway.id, "telegram_id": 2002, "votes": 1},
    )

    result = await storage.merge_snapshot_records({
        old_giveaway.id: old_giveaway.to_wire(),
        old_participant.id: old_participant.to_wire(),
        old_vote.id: old_vote.to_wire(),
        missing_participant.id: missing_participant.to_wire(),
    })

    assert result["protected_active_giveaway_records"] == 4
    assert result["added"] == 0
    assert (await records.get(giveaway.id)).data["state"] == "ACTIVE"
    assert (await records.get(participant.id)).data["votes"] == 4
    assert (await records.get(vote.id)).status == "valid"
    assert await records.get(missing_participant.id) is None


@pytest.mark.asyncio
async def test_bulk_merge_rejects_malformed_record_before_any_write(records, storage):
    await records.save(
        "USER",
        {"telegram_id": 4001},
        record_id="existing-user",
        status="active",
    )
    malformed = {
        "not-matching-id": {
            "type": "USER",
            "id": "another-id",
            "version": 1,
            "status": "active",
            "data": {"telegram_id": 4002},
        }
    }

    with pytest.raises(ValueError, match="invalid record"):
        await storage.merge_snapshot_records(malformed)

    assert await records.get("another-id") is None
    assert await records.get("existing-user") is not None


@pytest.mark.asyncio
async def test_bulk_merge_preserves_current_record_on_type_conflict(records, storage):
    current = await records.save(
        "USER",
        {"telegram_id": 5001},
        record_id="record-collision",
        status="active",
    )
    incoming = Record(
        type="GIVEAWAY",
        id=current.id,
        version=50,
        status="ACTIVE",
        data={"state": "ACTIVE"},
    )

    result = await storage.merge_snapshot_records({incoming.id: incoming.to_wire()})

    assert result["type_conflicts"] == 1
    actual = await records.get(current.id)
    assert actual.type == "USER"
    assert actual.data["telegram_id"] == 5001



@pytest.mark.asyncio
async def test_bulk_merge_archives_old_active_giveaways_instead_of_resuming(records, storage):
    old_giveaway = Record(
        type="GIVEAWAY",
        id="old-vps-active-giveaway",
        version=3,
        status="ACTIVE",
        data={"state": "ACTIVE", "title": "Old VPS campaign", "host_id": 7001},
    )
    old_participant = Record(
        type="PARTICIPANT",
        id="old-vps-participant",
        version=2,
        status="approved",
        data={"giveaway_id": old_giveaway.id, "telegram_id": 7002, "votes": 5},
    )

    result = await storage.merge_snapshot_records({
        old_giveaway.id: old_giveaway.to_wire(),
        old_participant.id: old_participant.to_wire(),
    })

    restored_giveaway = await records.get(old_giveaway.id)
    assert result["archived_legacy_active_giveaways"] == 1
    assert restored_giveaway.status == "ENDED"
    assert restored_giveaway.data["state"] == "ENDED"
    assert restored_giveaway.data["legacy_original_state"] == "ACTIVE"
    assert restored_giveaway.data["legacy_imported_as_historical"] is True
    # The participant/vote history is retained, but the old campaign does not resume.
    assert (await records.get(old_participant.id)).data["votes"] == 5



@pytest.mark.asyncio
async def test_legacy_active_snapshot_never_reactivates_current_ended_giveaway(records, storage):
    current = await records.save(
        "GIVEAWAY",
        {"state": "ENDED", "title": "Already ended on Railway"},
        record_id="ended-on-railway",
        status="ENDED",
    )
    old_active = Record(
        type="GIVEAWAY",
        id=current.id,
        version=999,
        status="ACTIVE",
        data={"state": "ACTIVE", "title": "Old active copy"},
        created_at=current.created_at,
        updated_at=current.updated_at + 9999,
    )

    result = await storage.merge_snapshot_records({old_active.id: old_active.to_wire()})

    after = await records.get(current.id)
    assert result["updated"] == 0
    assert result["unchanged"] == 1
    assert after.status == "ENDED"
    assert after.data["state"] == "ENDED"
