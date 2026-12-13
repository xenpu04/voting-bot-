from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from services.user_update_processor import UserKeyedUpdateProcessor


def update(user_id: int, *, vote: bool = False):
    query = SimpleNamespace(data="vote_confirm:participant") if vote else None
    message = SimpleNamespace(text=None, reply_text=None)
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=user_id),
        callback_query=query,
        effective_message=message,
    )


@pytest.mark.asyncio
async def test_same_user_updates_are_serialized_and_other_users_run_in_parallel():
    processor = UserKeyedUpdateProcessor(max_concurrent_updates=4, queue_size=16)
    await processor.initialize()

    first_started = asyncio.Event()
    release_first = asyncio.Event()
    other_user_finished = asyncio.Event()
    second_user_one_finished = asyncio.Event()
    events: list[str] = []

    async def first_update():
        events.append("user-1-first-start")
        first_started.set()
        await release_first.wait()
        events.append("user-1-first-end")

    async def second_update():
        events.append("user-1-second")
        second_user_one_finished.set()

    async def other_user_update():
        events.append("user-2")
        other_user_finished.set()

    task_one = asyncio.create_task(processor.process_update(update(1), first_update()))
    await asyncio.wait_for(first_started.wait(), timeout=1)
    task_two = asyncio.create_task(processor.process_update(update(1), second_update()))
    task_other = asyncio.create_task(processor.process_update(update(2), other_user_update()))

    await asyncio.wait_for(other_user_finished.wait(), timeout=1)
    assert "user-1-second" not in events

    release_first.set()
    await asyncio.gather(task_one, task_two, task_other)
    await processor.shutdown()
    assert second_user_one_finished.is_set()
    assert events.index("user-1-first-end") < events.index("user-1-second")


@pytest.mark.asyncio
async def test_updates_without_user_identity_are_processed():
    processor = UserKeyedUpdateProcessor(max_concurrent_updates=1, queue_size=8)
    await processor.initialize()
    called = asyncio.Event()
    item = SimpleNamespace(effective_user=None, effective_chat=None, callback_query=None, effective_message=None)

    async def run():
        called.set()

    await processor.process_update(item, run())
    await processor.shutdown()
    assert called.is_set()


@pytest.mark.asyncio
async def test_reserved_interactive_lane_runs_during_vote_surge():
    processor = UserKeyedUpdateProcessor(max_concurrent_updates=4, queue_size=8)
    await processor.initialize()

    vote_started = 0
    all_votes_started = asyncio.Event()
    release_votes = asyncio.Event()
    interactive_finished = asyncio.Event()

    async def vote_handler():
        nonlocal vote_started
        vote_started += 1
        if vote_started == 2:
            all_votes_started.set()
        await release_votes.wait()

    vote_tasks = [
        asyncio.create_task(processor.process_update(update(100 + i, vote=True), vote_handler()))
        for i in range(2)
    ]
    await asyncio.wait_for(all_votes_started.wait(), timeout=1)

    async def normal_handler():
        interactive_finished.set()

    await processor.process_update(update(999), normal_handler())
    await asyncio.wait_for(interactive_finished.wait(), timeout=1)

    release_votes.set()
    await asyncio.gather(*vote_tasks)
    await processor.shutdown()


@pytest.mark.asyncio
async def test_same_user_order_is_preserved_across_vote_and_interactive_lanes():
    processor = UserKeyedUpdateProcessor(max_concurrent_updates=4, queue_size=8)
    await processor.initialize()
    started = asyncio.Event()
    release = asyncio.Event()
    second_done = asyncio.Event()
    other_done = asyncio.Event()
    order: list[str] = []

    async def vote():
        order.append("vote-start")
        started.set()
        await release.wait()
        order.append("vote-end")

    async def same_user_command():
        order.append("same-user-command")
        second_done.set()

    async def other_user_command():
        order.append("other-user-command")
        other_done.set()

    first_task = asyncio.create_task(processor.process_update(update(700, vote=True), vote()))
    await asyncio.wait_for(started.wait(), timeout=1)
    second_task = asyncio.create_task(processor.process_update(update(700), same_user_command()))
    other_task = asyncio.create_task(processor.process_update(update(701), other_user_command()))

    await asyncio.wait_for(other_done.wait(), timeout=1)
    assert not second_done.is_set()

    release.set()
    await asyncio.gather(first_task, second_task, other_task)
    await processor.shutdown()
    assert order.index("vote-end") < order.index("same-user-command")


@pytest.mark.asyncio
async def test_vote_queue_overflow_explicitly_says_vote_was_not_recorded():
    processor = UserKeyedUpdateProcessor(max_concurrent_updates=2, queue_size=1)
    await processor.initialize()

    started = asyncio.Event()
    release = asyncio.Event()
    answers: list[tuple[str, bool]] = []

    class FakeQuery:
        data = "vote_confirm:entry"

        async def answer(self, text, show_alert=False):
            answers.append((text, show_alert))

    first_update = SimpleNamespace(effective_user=SimpleNamespace(id=900), callback_query=FakeQuery(), effective_chat=None, effective_message=None)
    second_update = SimpleNamespace(effective_user=SimpleNamespace(id=901), callback_query=FakeQuery(), effective_chat=None, effective_message=None)
    third_update = SimpleNamespace(effective_user=SimpleNamespace(id=902), callback_query=FakeQuery(), effective_chat=None, effective_message=None)

    async def blocked_vote():
        started.set()
        await release.wait()

    first = asyncio.create_task(processor.process_update(first_update, blocked_vote()))
    await asyncio.wait_for(started.wait(), timeout=1)

    async def queued_vote():
        return None

    await processor.process_update(second_update, queued_vote())
    await processor.process_update(third_update, queued_vote())
    assert answers
    assert "not recorded" in answers[0][0]
    assert answers[0][1] is True

    release.set()
    await first
    await processor.shutdown()
