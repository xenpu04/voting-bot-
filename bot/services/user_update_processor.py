"""Bounded concurrent update processing with per-user ordering.

Different Telegram users can be served in parallel, while updates belonging
to the same Telegram identity are serialized. This protects stateful flows
that use PTB's context.user_data (entry name, photo submission, payment proof,
wizard state) from overlapping updates from the same person.
"""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable

from telegram.ext import BaseUpdateProcessor


class UserKeyedUpdateProcessor(BaseUpdateProcessor):
    """Limit global concurrency and serialize updates by effective user ID."""

    def __init__(self, max_concurrent_updates: int = 16) -> None:
        super().__init__(max_concurrent_updates=max_concurrent_updates)
        self._user_locks: dict[int, tuple[asyncio.Lock, int]] = {}

    async def initialize(self) -> None:
        self._user_locks.clear()

    async def shutdown(self) -> None:
        self._user_locks.clear()

    @staticmethod
    def _user_id(update: Any) -> int | None:
        user = getattr(update, "effective_user", None)
        user_id = getattr(user, "id", None)
        try:
            return int(user_id) if user_id is not None else None
        except (TypeError, ValueError):
            return None

    async def do_process_update(self, update: Any, coroutine: Awaitable[Any]) -> None:
        user_id = self._user_id(update)
        if user_id is None:
            await coroutine
            return

        entry = self._user_locks.get(user_id)
        if entry is None:
            lock = asyncio.Lock()
            active = 0
        else:
            lock, active = entry
        self._user_locks[user_id] = (lock, active + 1)

        try:
            async with lock:
                await coroutine
        finally:
            current = self._user_locks.get(user_id)
            if current is not None:
                current_lock, active = current
                if active <= 1:
                    self._user_locks.pop(user_id, None)
                else:
                    self._user_locks[user_id] = (current_lock, active - 1)
