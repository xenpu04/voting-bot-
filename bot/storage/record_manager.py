"""
storage/record_manager.py
Thin typed convenience layer over TelegramStorage so services don't have
to remember record-type strings everywhere.
"""
from __future__ import annotations
from typing import Any
from storage.telegram_storage import TelegramStorage
from storage.models import Record


class RecordManager:
    def __init__(self, storage: TelegramStorage):
        self.storage = storage

    # Generic passthroughs
    async def save(self, type_: str, data: dict[str, Any], **kw) -> Record:
        return await self.storage.save_record(type_, data, **kw)

    async def update(self, record_id: str, **kw) -> Record | None:
        return await self.storage.update_record(record_id, **kw)

    async def try_transition(
        self, record_id: str, expected_status: str, new_status: str, data: dict[str, Any] | None = None
    ) -> Record | None:
        """Atomic compare-and-swap — see TelegramStorage.try_transition."""
        return await self.storage.try_transition(record_id, expected_status, new_status, data=data)

    async def try_transition_and_adjust_votes(
        self,
        record_id: str,
        expected_status: str,
        new_status: str,
        participant_id: str,
        votes_delta: int,
        data: dict[str, Any] | None = None,
    ) -> tuple[Record | None, Record | None]:
        """Atomically transition a vote and adjust its participant count."""
        return await self.storage.try_transition_and_adjust_votes(
            record_id, expected_status, new_status, participant_id, votes_delta, data=data
        )

    async def adjust_participant_votes(self, participant_id: str, delta: int) -> Record | None:
        """Atomically apply a vote delta; see TelegramStorage.adjust_participant_votes."""
        return await self.storage.adjust_participant_votes(participant_id, delta)

    async def save_if_unique(
        self, type_: str, unique_fields: dict[str, Any], data: dict[str, Any], status: str = "active"
    ) -> tuple[Record, bool]:
        """Atomic find-or-create — see TelegramStorage.save_if_unique."""
        return await self.storage.save_if_unique(type_, unique_fields, data, status=status)

    async def cast_or_switch_single_vote(
        self, giveaway_id: str, participant_id: str, voter_id: int, data: dict[str, Any]
    ) -> tuple[Record | None, str, str | None]:
        """Atomically create, restore, or move a voter's single campaign vote."""
        return await self.storage.cast_or_switch_single_vote(
            giveaway_id, participant_id, voter_id, data
        )

    async def get(self, record_id: str) -> Record | None:
        return await self.storage.get_record(record_id)

    async def delete(self, record_id: str) -> bool:
        return await self.storage.delete_record(record_id)

    async def save_giveaway_if_channel_available(
        self, data: dict[str, Any], status: str = "ACTIVE"
    ) -> tuple[Record, bool, bool]:
        """Atomic giveaway creation, including active destination-channel conflict checks."""
        return await self.storage.save_giveaway_if_channel_available(data, status=status)

    async def list(self, type_: str, status: str | None = None) -> list[Record]:
        return await self.storage.list_records(type_, status=status)

    async def find(self, type_: str, **field_equals) -> list[Record]:
        return await self.storage.find_records(type_, field_equals)

    async def find_one(self, type_: str, **field_equals) -> Record | None:
        results = await self.storage.find_records(type_, field_equals, limit=1)
        return results[0] if results else None
