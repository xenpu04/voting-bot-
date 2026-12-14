"""Priority-isolated Telegram update dispatch with per-user ordering.

Vote callbacks/deep links have a dedicated bounded worker lane. Normal
commands, moderation, channel management and profile actions have reserved
workers so a burst of votes cannot occupy every Bot handler worker.

Updates from the same Telegram user/chat are serialized across both lanes.
If a bounded lane is full, the update is explicitly rejected with a retry
message; the Bot never silently records or drops an unprocessed vote.
"""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from typing import Any, Awaitable

from telegram.ext import BaseUpdateProcessor

logger = logging.getLogger("update_processor")


class UserKeyedUpdateProcessor(BaseUpdateProcessor):
    """Bounded vote/interactive lanes with one sequential queue per identity."""

    def __init__(self, max_concurrent_updates: int = 16, queue_size: int = 256) -> None:
        super().__init__(max_concurrent_updates=max_concurrent_updates)
        self._queue_size = max(1, int(queue_size))
        self._single_lane = max_concurrent_updates <= 1

        if self._single_lane:
            worker_counts = {"all": 1}
            capacities = {"all": self._queue_size}
        else:
            interactive_workers = min(4, max(1, max_concurrent_updates // 2))
            worker_counts = {
                "vote": max(1, max_concurrent_updates - interactive_workers),
                "interactive": interactive_workers,
            }
            interactive_capacity = max(1, self._queue_size // 4)
            capacities = {
                "vote": max(1, self._queue_size - interactive_capacity),
                "interactive": interactive_capacity,
            }

        self._worker_counts = worker_counts
        self._capacities = capacities
        self._ready_queues: dict[str, asyncio.Queue] = {
            lane: asyncio.Queue(maxsize=capacities[lane]) for lane in worker_counts
        }
        self._workers: dict[str, list[asyncio.Task]] = {lane: [] for lane in worker_counts}

        # A key has at most one ready/active worker at a time. Its deque holds
        # all later updates in arrival order, even when they belong to a
        # different worker lane.
        self._pending_by_key: dict[tuple[str, int], deque[tuple[Awaitable[Any], str]]] = {}
        self._scheduled_keys: set[tuple[str, int]] = set()
        self._pending_counts = {lane: 0 for lane in worker_counts}
        self._admission_lock = asyncio.Lock()

    async def initialize(self) -> None:
        if any(self._workers.values()):
            return
        for lane, count in self._worker_counts.items():
            queue = self._ready_queues[lane]
            for index in range(count):
                task = asyncio.create_task(
                    self._worker(lane, queue),
                    name=f"zevix-update-{lane}-{index + 1}",
                )
                self._workers[lane].append(task)

    async def shutdown(self) -> None:
        if not any(self._workers.values()):
            return
        # Application stops fetching updates before shutting down its processor.
        await asyncio.gather(*(queue.join() for queue in self._ready_queues.values()))
        for lane, workers in self._workers.items():
            queue = self._ready_queues[lane]
            for _ in workers:
                await queue.put(None)
        await asyncio.gather(
            *(task for workers in self._workers.values() for task in workers),
            return_exceptions=True,
        )
        self._workers = {lane: [] for lane in self._worker_counts}
        self._pending_by_key.clear()
        self._scheduled_keys.clear()
        self._pending_counts = {lane: 0 for lane in self._worker_counts}

    @staticmethod
    def _key(update: Any) -> tuple[str, int]:
        user = getattr(update, "effective_user", None)
        user_id = getattr(user, "id", None)
        if user_id is not None:
            try:
                return ("user", int(user_id))
            except (TypeError, ValueError):
                pass
        chat = getattr(update, "effective_chat", None)
        chat_id = getattr(chat, "id", None)
        if chat_id is not None:
            try:
                return ("chat", int(chat_id))
            except (TypeError, ValueError):
                pass
        return ("update", id(update))

    @staticmethod
    def _is_vote_update(update: Any) -> bool:
        query = getattr(update, "callback_query", None)
        callback_data = str(getattr(query, "data", "") or "")
        if callback_data.startswith(("vote_confirm:", "vote:", "vote_confirm|", "vote|")):
            return True

        message = getattr(update, "effective_message", None)
        text = str(getattr(message, "text", "") or "").strip()
        parts = text.split(maxsplit=1)
        if len(parts) == 2 and parts[0].split("@", 1)[0] == "/start":
            return parts[1].startswith("vote_")
        return False

    def _lane_for(self, update: Any) -> str:
        if self._single_lane:
            return "all"
        return "vote" if self._is_vote_update(update) else "interactive"

    async def _send_busy_response(self, update: Any, lane: str) -> None:
        if lane == "vote":
            message = "The vote queue is temporarily full. Your vote was not recorded. Please try again shortly."
        else:
            message = "The Bot is handling heavy traffic. This action was not processed; please retry."
        query = getattr(update, "callback_query", None)
        try:
            if query is not None:
                await query.answer(message, show_alert=True)
                return
            reply = getattr(getattr(update, "effective_message", None), "reply_text", None)
            if callable(reply):
                await reply(message)
        except Exception:
            logger.info("Could not deliver queue-full notice to the user", exc_info=True)

    async def do_process_update(self, update: Any, coroutine: Awaitable[Any]) -> None:
        lane = self._lane_for(update)
        key = self._key(update)
        rejected = False

        async with self._admission_lock:
            if self._pending_counts[lane] >= self._capacities[lane]:
                rejected = True
            else:
                pending = self._pending_by_key.setdefault(key, deque())
                pending.append((coroutine, lane))
                self._pending_counts[lane] += 1
                if key not in self._scheduled_keys:
                    self._scheduled_keys.add(key)
                    self._ready_queues[lane].put_nowait(key)

        if rejected:
            close = getattr(coroutine, "close", None)
            if callable(close):
                close()
            await self._send_busy_response(update, lane)
            return

    async def _worker(self, lane: str, ready_queue: asyncio.Queue) -> None:
        while True:
            key = await ready_queue.get()
            if key is None:
                ready_queue.task_done()
                return

            coroutine: Awaitable[Any] | None = None
            current_lane = lane
            async with self._admission_lock:
                pending = self._pending_by_key.get(key)
                if pending:
                    coroutine, current_lane = pending.popleft()
                    self._pending_counts[current_lane] = max(0, self._pending_counts[current_lane] - 1)

            try:
                if coroutine is not None:
                    await coroutine
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unhandled exception in queued %s update", current_lane)
            finally:
                async with self._admission_lock:
                    pending = self._pending_by_key.get(key)
                    if pending:
                        next_lane = pending[0][1]
                        # There can be at most capacity-1 other ready identities:
                        # this identity's pending update is included in its lane cap.
                        self._ready_queues[next_lane].put_nowait(key)
                    else:
                        self._pending_by_key.pop(key, None)
                        self._scheduled_keys.discard(key)
                ready_queue.task_done()
