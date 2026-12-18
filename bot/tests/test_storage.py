import pytest


@pytest.mark.asyncio
async def test_save_and_get_record(records):
    rec = await records.save("PARTICIPANT", {"name": "Rahul", "votes": 0})
    fetched = await records.get(rec.id)
    assert fetched is not None
    assert fetched.data["name"] == "Rahul"


@pytest.mark.asyncio
async def test_update_bumps_version_and_preserves_history(records):
    rec = await records.save("PARTICIPANT", {"name": "Rahul", "votes": 0})
    updated = await records.update(rec.id, data={"votes": 5})
    assert updated.version == 2
    assert updated.data["votes"] == 5
    assert updated.data["name"] == "Rahul"  # merged, not overwritten


@pytest.mark.asyncio
async def test_find_by_field(records):
    await records.save("PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 111})
    await records.save("PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 222})
    await records.save("PARTICIPANT", {"giveaway_id": "g2", "telegram_id": 333})
    results = await records.find("PARTICIPANT", giveaway_id="g1")
    assert len(results) == 2


@pytest.mark.asyncio
async def test_stop_cleanly_finishes_writer_task_no_pending_task_left(storage):
    """Reproduces the reported shutdown bug: previously stop() called
    self._writer_task.cancel() without awaiting the task afterwards, so
    the task was still technically 'pending' the moment the process's
    event loop closed, producing 'Task was destroyed but it is pending!'
    followed by a RuntimeError('Event loop is closed') in the logs on
    every shutdown. After stop() returns, the task must be fully done
    (cancelled), not merely scheduled for cancellation."""
    storage.start()
    assert storage._writer_task is not None
    assert not storage._writer_task.done()

    await storage.stop()

    assert storage._writer_task.done()
    assert storage._writer_task.cancelled()


@pytest.mark.asyncio
async def test_storage_shutdown_bounds_a_stalled_telegram_audit_mirror(storage):
    """A Telegram storage outage must not hold a graceful deploy indefinitely."""
    import asyncio
    from storage.models import Record

    async def stalled_send(_record):
        await asyncio.sleep(30)

    storage._send_to_telegram = stalled_send
    storage._write_queue.put_nowait(
        Record(type="GIVEAWAY", id="g1", version=1, status="ACTIVE", data={"state": "ACTIVE"})
    )
    storage._pending_writes = 1
    storage.start()
    await asyncio.sleep(0)

    await storage.stop(timeout_seconds=0.01)

    assert storage._writer_task is not None
    assert storage._writer_task.done()
    assert storage._writer_task.cancelled()
    assert storage._write_queue.empty()


@pytest.mark.asyncio
async def test_snapshot_survives_reindex(storage):
    await storage.save_record("PARTICIPANT", {"name": "Test"})
    storage._by_id.clear()
    storage._by_type.clear()
    result = await storage.rebuild_indexes()
    assert result["loaded"] == 1


@pytest.mark.asyncio
async def test_indexed_find_updates_and_removes_field_entries(storage, records):
    first = await records.save("VOTE", {"giveaway_id": "g1", "participant_id": "p1", "voter_id": 101})
    await records.save("VOTE", {"giveaway_id": "g1", "participant_id": "p2", "voter_id": 202})

    found = await records.find("VOTE", giveaway_id="g1", voter_id=101)
    assert [row.id for row in found] == [first.id]

    await records.update(first.id, data={"voter_id": 303})
    assert await records.find("VOTE", giveaway_id="g1", voter_id=101) == []
    assert [row.id for row in await records.find("VOTE", giveaway_id="g1", voter_id=303)] == [first.id]

    assert await records.delete(first.id) is True
    assert await records.find("VOTE", giveaway_id="g1", voter_id=303) == []


@pytest.mark.asyncio
async def test_save_if_unique_remains_atomic_with_indexed_candidates(records):
    import asyncio

    async def insert():
        return await records.save_if_unique(
            "VOTE",
            {"giveaway_id": "g1", "participant_id": "p1", "voter_id": 777},
            {"giveaway_id": "g1", "participant_id": "p1", "voter_id": 777},
            status="valid",
        )

    results = await asyncio.gather(*(insert() for _ in range(40)))
    assert sum(1 for _, created in results if created) == 1
    assert len(await records.find("VOTE", giveaway_id="g1", voter_id=777)) == 1


def test_telegram_audit_queue_is_bounded_and_reports_overflow(storage):
    import asyncio
    from storage.telegram_storage import TELEGRAM_AUDIT_QUEUE_MAXSIZE
    from storage.models import Record

    storage._write_queue = asyncio.Queue(maxsize=1)
    first = Record(type="VOTE", id="v1", version=1, status="valid", data={})
    second = Record(type="VOTE", id="v2", version=1, status="valid", data={})

    storage._queue_write(first)
    storage._queue_write(second)

    assert storage._write_queue.maxsize == 1
    assert storage._write_queue.qsize() == 1
    assert storage._dropped_writes == 1
    assert storage.health()["status"] == "DEGRADED"
    assert TELEGRAM_AUDIT_QUEUE_MAXSIZE > 0


@pytest.mark.asyncio
async def test_audit_queue_keeps_each_record_version_immutable(records, storage):
    created = await records.save("PARTICIPANT", {"name": "Original"})
    await records.update(created.id, data={"name": "Updated"})

    first = storage._write_queue.get_nowait()
    second = storage._write_queue.get_nowait()

    assert first.id == second.id == created.id
    assert first.version == 1
    assert first.data["name"] == "Original"
    assert second.version == 2
    assert second.data["name"] == "Updated"


@pytest.mark.asyncio
async def test_indexed_find_preserves_none_and_missing_optional_field_semantics(records):
    await records.save("CHANNEL", {"owner_id": 123, "username": None})
    await records.save("CHANNEL", {"owner_id": 123})
    found = await records.find("CHANNEL", owner_id=123, username=None)
    assert len(found) == 2
