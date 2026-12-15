from __future__ import annotations

import asyncio

import pytest

from services.vote_service import VoteService


async def _seed_vote(records, audit):
    await records.save(
        "GIVEAWAY",
        {"multi_vote_enabled": True, "allow_self_vote": False},
        record_id="atomic-membership-giveaway",
        status="ACTIVE",
    )
    participant = await records.save(
        "PARTICIPANT",
        {
            "giveaway_id": "atomic-membership-giveaway",
            "telegram_id": 90001,
            "votes": 0,
            "name": "Atomicity contestant",
        },
        status="approved",
    )
    service = VoteService(records, audit)
    await service.add_manual_vote(
        "atomic-membership-giveaway", participant.id, host_id=80001, amount=2
    )
    vote = await service.cast_vote(
        "atomic-membership-giveaway",
        participant.id,
        voter_id=70001,
        voter_name="Membership voter",
    )
    assert (await records.get(participant.id)).data["votes"] == 3
    return service, participant, vote


@pytest.mark.asyncio
async def test_concurrent_membership_transitions_are_atomic_and_preserve_manual_votes(records, audit):
    service, participant, vote = await _seed_vote(records, audit)

    deductions = await asyncio.gather(*[
        service.deduct_for_membership_leave(
            "atomic-membership-giveaway", 70001, participant.id
        )
        for _ in range(20)
    ])
    assert sum(result is not None for result in deductions) == 1
    assert (await records.get(vote.id)).status == "deducted"
    assert (await records.get(participant.id)).data["votes"] == 2

    restorations = await asyncio.gather(*[
        service.restore_after_membership_rejoin(
            "atomic-membership-giveaway", 70001, participant.id
        )
        for _ in range(20)
    ])
    assert sum(result is not None for result in restorations) == 1
    assert (await records.get(vote.id)).status == "valid"
    assert (await records.get(participant.id)).data["votes"] == 3

    manual = await records.find("MANUAL_VOTE", giveaway_id="atomic-membership-giveaway")
    assert len(manual) == 1
    assert manual[0].status == "valid"
    assert manual[0].data["amount"] == 2


@pytest.mark.asyncio
async def test_failed_snapshot_commit_rolls_back_vote_and_participant_together(records, audit, monkeypatch):
    service, participant, vote = await _seed_vote(records, audit)
    original_persist = records.storage._persist_snapshot

    def fail_persist():
        raise OSError("simulated disk failure before atomic snapshot commit")

    monkeypatch.setattr(records.storage, "_persist_snapshot", fail_persist)
    with pytest.raises(OSError, match="simulated disk failure"):
        await service.deduct_for_membership_leave(
            "atomic-membership-giveaway", 70001, participant.id
        )

    assert (await records.get(vote.id)).status == "valid"
    assert (await records.get(participant.id)).data["votes"] == 3
    monkeypatch.setattr(records.storage, "_persist_snapshot", original_persist)


@pytest.mark.asyncio
async def test_membership_reconcile_lock_serializes_same_voter_but_not_other_voters(records, audit):
    service = VoteService(records, audit)
    entered = asyncio.Event()
    release = asyncio.Event()
    order = []

    async def first():
        async with service.membership_reconcile_lock("giveaway-a", 123):
            order.append("first-enter")
            entered.set()
            await release.wait()
            order.append("first-exit")

    async def second():
        await entered.wait()
        async with service.membership_reconcile_lock("giveaway-a", 123):
            order.append("second-enter")

    async def independent():
        async with service.membership_reconcile_lock("giveaway-a", 456):
            order.append("independent-enter")

    first_task = asyncio.create_task(first())
    second_task = asyncio.create_task(second())
    await entered.wait()
    await independent()
    assert "independent-enter" in order
    assert "second-enter" not in order
    release.set()
    await asyncio.gather(first_task, second_task)
    assert order.index("first-exit") < order.index("second-enter")
    assert service._membership_locks == {}
