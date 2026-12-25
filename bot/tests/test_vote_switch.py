import asyncio

import pytest

from services.vote_service import VoteError, VoteService


async def _single_vote_fixture(records, audit, giveaway_id="switch-giveaway"):
    await records.save(
        "GIVEAWAY",
        {"multi_vote_enabled": False, "state": "ACTIVE"},
        record_id=giveaway_id,
    )
    first = await records.save(
        "PARTICIPANT",
        {"giveaway_id": giveaway_id, "telegram_id": 1001, "votes": 0, "name": "First"},
        status="approved",
    )
    second = await records.save(
        "PARTICIPANT",
        {"giveaway_id": giveaway_id, "telegram_id": 1002, "votes": 0, "name": "Second"},
        status="approved",
    )
    return VoteService(records, audit), first, second


@pytest.mark.asyncio
async def test_multi_off_switch_moves_the_same_vote_and_switches_back(records, audit):
    service, first, second = await _single_vote_fixture(records, audit)

    original = await service.cast_vote("switch-giveaway", first.id, voter_id=7001)
    assert (await records.get(first.id)).data["votes"] == 1
    assert (await records.get(second.id)).data["votes"] == 0

    moved = await service.cast_vote("switch-giveaway", second.id, voter_id=7001)
    assert moved.id == original.id
    assert moved.data["participant_id"] == second.id
    assert moved.data["last_vote_action"] == "switched"
    assert moved.data["last_switch_from_participant_id"] == first.id
    assert moved.data["switch_count"] == 1
    assert (await records.get(first.id)).data["votes"] == 0
    assert (await records.get(second.id)).data["votes"] == 1

    moved_back = await service.cast_vote("switch-giveaway", first.id, voter_id=7001)
    assert moved_back.id == original.id
    assert moved_back.data["participant_id"] == first.id
    assert moved_back.data["switch_count"] == 2
    assert (await records.get(first.id)).data["votes"] == 1
    assert (await records.get(second.id)).data["votes"] == 0

    votes = await records.find("VOTE", giveaway_id="switch-giveaway", voter_id=7001)
    assert len(votes) == 1
    switch_logs = await records.find("AUDIT", action="vote_switched")
    assert len([row for row in switch_logs if row.data.get("giveaway_id") == "switch-giveaway"]) == 2


@pytest.mark.asyncio
async def test_multi_off_repeat_vote_for_same_contestant_is_not_double_counted(records, audit):
    service, first, second = await _single_vote_fixture(records, audit)

    await service.cast_vote("switch-giveaway", first.id, voter_id=7002)
    with pytest.raises(VoteError, match="already_voted"):
        await service.cast_vote("switch-giveaway", first.id, voter_id=7002)

    assert (await records.get(first.id)).data["votes"] == 1
    assert (await records.get(second.id)).data["votes"] == 0


@pytest.mark.asyncio
async def test_multi_off_switch_after_membership_deduction_does_not_subtract_twice(records, audit):
    service, first, second = await _single_vote_fixture(records, audit, "deducted-switch")

    await service.cast_vote("deducted-switch", first.id, voter_id=7003)
    await service.deduct_for_membership_leave("deducted-switch", 7003, first.id)
    assert (await records.get(first.id)).data["votes"] == 0

    moved = await service.cast_vote("deducted-switch", second.id, voter_id=7003)

    assert moved.data["participant_id"] == second.id
    assert moved.status == "valid"
    assert (await records.get(first.id)).data["votes"] == 0
    assert (await records.get(second.id)).data["votes"] == 1


@pytest.mark.asyncio
async def test_concurrent_multi_off_votes_leave_exactly_one_active_vote(records, audit):
    service, first, second = await _single_vote_fixture(records, audit, "concurrent-switch")

    await asyncio.gather(
        service.cast_vote("concurrent-switch", first.id, voter_id=7004),
        service.cast_vote("concurrent-switch", second.id, voter_id=7004),
    )

    first_total = (await records.get(first.id)).data["votes"]
    second_total = (await records.get(second.id)).data["votes"]
    assert first_total + second_total == 1
    active = await records.find("VOTE", giveaway_id="concurrent-switch", voter_id=7004)
    assert len(active) == 1
    assert active[0].status == "valid"
    assert active[0].data["participant_id"] in {first.id, second.id}


@pytest.mark.asyncio
async def test_multi_on_keeps_existing_multiple_contestant_rule(records, audit):
    await records.save(
        "GIVEAWAY",
        {"multi_vote_enabled": True, "state": "ACTIVE"},
        record_id="multi-on",
    )
    first = await records.save(
        "PARTICIPANT",
        {"giveaway_id": "multi-on", "telegram_id": 2001, "votes": 0, "name": "First"},
        status="approved",
    )
    second = await records.save(
        "PARTICIPANT",
        {"giveaway_id": "multi-on", "telegram_id": 2002, "votes": 0, "name": "Second"},
        status="approved",
    )
    service = VoteService(records, audit)

    await service.cast_vote("multi-on", first.id, voter_id=7005)
    await service.cast_vote("multi-on", second.id, voter_id=7005)

    assert (await records.get(first.id)).data["votes"] == 1
    assert (await records.get(second.id)).data["votes"] == 1
    votes = await records.find("VOTE", giveaway_id="multi-on", voter_id=7005)
    assert len(votes) == 2

@pytest.mark.asyncio
async def test_stale_membership_transition_cannot_deduct_after_vote_switch(records, audit):
    service, first, second = await _single_vote_fixture(records, audit, "stale-membership-switch")

    original = await service.cast_vote("stale-membership-switch", first.id, voter_id=7006)
    # Regression: simulate a membership worker that read the old vote before the switch,
    # then reaches storage only after the vote has moved to the second entry.
    await service.cast_vote("stale-membership-switch", second.id, voter_id=7006)

    changed, participant = await records.try_transition_and_adjust_votes(
        original.id,
        expected_status="valid",
        new_status="deducted",
        participant_id=first.id,
        votes_delta=-1,
        data={"deduction_reason": "left_required_channel"},
    )

    assert changed is None
    assert participant is None
    assert (await records.get(first.id)).data["votes"] == 0
    assert (await records.get(second.id)).data["votes"] == 1
    current_vote = await records.get(original.id)
    assert current_vote.status == "valid"
    assert current_vote.data["participant_id"] == second.id
