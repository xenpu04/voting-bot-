from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from services.user_update_processor import UserKeyedUpdateProcessor


@pytest.mark.asyncio
async def test_user_processor_serializes_same_user_but_runs_other_users_in_parallel():
    processor = UserKeyedUpdateProcessor(max_concurrent_updates=3)
    await processor.initialize()

    first_started = asyncio.Event()
    release_first = asyncio.Event()
    other_user_finished = asyncio.Event()
    events: list[str] = []

    async def first_update():
        events.append("user-1-first-start")
        first_started.set()
        await release_first.wait()
        events.append("user-1-first-end")

    async def second_update():
        events.append("user-1-second")

    async def other_user_update():
        events.append("user-2")
        other_user_finished.set()

    user_one = SimpleNamespace(effective_user=SimpleNamespace(id=1))
    user_two = SimpleNamespace(effective_user=SimpleNamespace(id=2))

    first_task = asyncio.create_task(processor.process_update(user_one, first_update()))
    await asyncio.wait_for(first_started.wait(), timeout=1)
    second_task = asyncio.create_task(processor.process_update(user_one, second_update()))
    other_task = asyncio.create_task(processor.process_update(user_two, other_user_update()))

    await asyncio.wait_for(other_user_finished.wait(), timeout=1)
    assert "user-1-second" not in events
    assert "user-2" in events

    release_first.set()
    await asyncio.gather(first_task, second_task, other_task)
    assert events.index("user-1-first-end") < events.index("user-1-second")
    await processor.shutdown()


@pytest.mark.asyncio
async def test_user_processor_handles_updates_without_user_identity():
    processor = UserKeyedUpdateProcessor(max_concurrent_updates=1)
    await processor.initialize()
    called = asyncio.Event()

    async def run():
        called.set()

    await processor.process_update(SimpleNamespace(effective_user=None), run())
    assert called.is_set()
    await processor.shutdown()
