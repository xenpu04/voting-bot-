"""
storage/telegram_storage.py

Persistent storage engine that uses a private Telegram chat as the record
store, as required. Read this module's docstring in full — it documents a
real Telegram Bot API limitation and the legitimate workaround used here.

=====================================================================
KNOWN TELEGRAM LIMITATION (documented per project instructions)
=====================================================================
The Bot API has no method for a bot to fetch historical message content by
message_id, and no "list/search chat history" method. A bot only ever sees
message content at the moment it sends or receives it. This means a bot
cannot, by itself, reconstruct message *content* from Telegram after total
loss of local state — there is no legitimate way around this, and this
codebase does not pretend otherwise.

The closest correct, honest design (used here) is a two-tier model:

  1. TELEGRAM CHAT = durable, human-readable, tamper-evident record of
     everything that ever happened (every record version and audit event
     is posted as its own message). A human (owner) can always scroll it,
     search it, or export it. This satisfies "private Telegram storage"
     and "audit trail" requirements.

  2. LOCAL SNAPSHOT FILE (runtime_cache/snapshot.json) = the fast index
     the bot actually reads from. It is written synchronously every time
     a record is saved/updated, so a normal restart (the common case:
     process restart, redeploy without volume loss) recovers instantly
     with zero Telegram API calls. This file holds only structured data
     the bot itself generated — never secrets.

If the local snapshot is ever lost (e.g. a fresh volume) the bot CANNOT
automatically replay history from Telegram — no Bot API call makes that
possible. In that disaster scenario the bot starts with an empty index
but keeps posting new records normally; the OWNER can manually reconcile
using the human-readable message history in the storage chat. This is
called out explicitly in /admin -> Storage rather than silently failing
or falsely claiming full auto-recovery.

For typical hosting (Railway with a persistent volume, or any host that
keeps the working directory between restarts) this gives real crash
recovery. If you deploy somewhere with an ephemeral filesystem on every
restart, mount a small persistent volume for `runtime_cache/` — that is
the one piece of local disk this design relies on. This is a deliberate,
documented trade-off, not a hidden shortcut.
=====================================================================
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import time
from typing import Any, Optional

from telegram import Bot
from telegram.error import RetryAfter, TelegramError

from storage.models import Record, new_id

logger = logging.getLogger("storage")

SNAPSHOT_DIR = "runtime_cache"
SNAPSHOT_PATH = os.path.join(SNAPSHOT_DIR, "snapshot.json")
TELEGRAM_AUDIT_QUEUE_MAXSIZE = 2000
INDEXED_FIELDS = frozenset({
    "giveaway_id", "participant_id", "voter_id", "telegram_id", "user_id",
    "host_id", "owner_id", "chat_id", "channel_id", "payment_id",
    "reference", "code", "key", "record_id", "bot_id",
})


class TelegramStorage:
    """
    save_record / update_record / get_record / search_records / list_records
    / append_event / create_version / recover_record / rebuild_indexes
    """

    def __init__(self, bot: Bot, storage_chat_id: int):
        self.bot = bot
        self.storage_chat_id = storage_chat_id
        self._lock = asyncio.Lock()

        # In-memory indexes (the runtime cache described above)
        self._by_id: dict[str, Record] = {}
        self._by_type: dict[str, set[str]] = {}
        self._field_index: dict[tuple[str, str, str], set[str]] = {}
        self._write_failures = 0
        self._dropped_writes = 0
        self._last_write_ok: float | None = None
        self._last_write_error: str | None = None

        # ------------------------------------------------------------
        # PERF: background write-behind queue.
        # The bot's own responsiveness (vote confirmed, button updates,
        # etc.) must never wait on a Telegram HTTP round-trip. The index
        # + local snapshot (see _persist_snapshot) are the bot's real
        # source of truth and are updated synchronously and instantly;
        # the copy posted to the human-readable storage chat is posted
        # by a single background worker that drains this queue in order,
        # so the audit trail still lands in the same order it was
        # produced, it just no longer blocks the caller. See start().
        # ------------------------------------------------------------
        self._write_queue: asyncio.Queue[Record] = asyncio.Queue(maxsize=TELEGRAM_AUDIT_QUEUE_MAXSIZE)
        self._writer_task: asyncio.Task | None = None
        self._pending_writes = 0

        os.makedirs(SNAPSHOT_DIR, exist_ok=True)

    def start(self) -> None:
        """Start the background Telegram-writer task. Call once, after the
        event loop is running (e.g. from post_init). Safe to call more
        than once — later calls are no-ops while a task is already alive."""
        if self._writer_task is None or self._writer_task.done():
            self._writer_task = asyncio.create_task(self._writer_loop())

    async def stop(self, timeout_seconds: float = 15.0) -> None:
        """Drain the audit mirror queue, but never let a network outage hang deploys.

        Every application record is synchronously checkpointed to the local
        snapshot before this queue is used. The Telegram storage-chat copy is
        a secondary audit mirror. During shutdown we give that mirror a bounded
        drain window, then cancel the worker and discard only the remaining
        mirror copies; the authoritative snapshot is left untouched.
        """
        task = self._writer_task
        if task is None:
            return

        try:
            await asyncio.wait_for(self._write_queue.join(), timeout=max(0.1, float(timeout_seconds)))
        except asyncio.TimeoutError:
            queued = self._write_queue.qsize()
            logger.warning(
                "Telegram audit mirror drain timed out with %d queued item(s); "
                "the synchronous local snapshot remains authoritative.",
                queued,
            )
            self._dropped_writes += queued

        if not task.done():
            task.cancel()
        try:
            await asyncio.wait_for(task, timeout=2.0)
        except asyncio.CancelledError:
            pass
        except asyncio.TimeoutError:
            logger.error("Telegram audit writer did not stop within the final shutdown grace period.")
        except Exception:
            logger.exception("Writer task raised during shutdown")

        # The process is exiting; acknowledge any mirror-only items left in
        # the bounded queue so Queue.join() cannot remain permanently blocked
        # if shutdown cleanup is invoked again by a host wrapper.
        while True:
            try:
                self._write_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            else:
                self._pending_writes = max(0, self._pending_writes - 1)
                self._write_queue.task_done()

    # ------------------------------------------------------------------
    # Startup / recovery
    # ------------------------------------------------------------------
    async def rebuild_indexes(self) -> dict[str, Any]:
        """
        Startup sequence per spec section 5/88:
        load local snapshot (fast path) -> validate -> build indexes.
        Telegram itself cannot be replayed (see module docstring), so the
        snapshot IS the recovery mechanism.
        """
        self._by_id.clear()
        self._by_type.clear()
        self._field_index.clear()
        loaded = 0
        corrupt = 0
        if os.path.exists(SNAPSHOT_PATH):
            try:
                with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                for rid, payload in raw.get("records", {}).items():
                    try:
                        rec = Record.from_wire(payload, message_id=payload.get("message_id"))
                        self._index_record(rec)
                        loaded += 1
                    except Exception:
                        corrupt += 1
                        logger.warning("Skipped corrupt snapshot record %s", rid)
            except Exception as e:
                logger.error("Snapshot unreadable, starting with empty index: %s", e)
        else:
            logger.warning(
                "No local snapshot found. Starting with an EMPTY index. "
                "Telegram message history cannot be auto-replayed (see "
                "storage/telegram_storage.py docstring) — this is expected "
                "on first run, or requires manual owner reconciliation "
                "after a disaster loss of runtime_cache/."
            )
            # Create a valid empty checkpoint on first boot. This lets the
            # scheduled encrypted-backup job run even before the first user
            # creates a giveaway, without confusing absence with corruption.
            await asyncio.to_thread(self._persist_snapshot)

        return {"loaded": loaded, "corrupt": corrupt}

    @staticmethod
    def _index_token(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)

    def _remove_record_indexes(self, rec: Record) -> None:
        type_ids = self._by_type.get(rec.type)
        if type_ids is not None:
            type_ids.discard(rec.id)
            if not type_ids:
                self._by_type.pop(rec.type, None)
        for field in INDEXED_FIELDS:
            if field not in rec.data:
                continue
            key = (rec.type, field, self._index_token(rec.data[field]))
            bucket = self._field_index.get(key)
            if bucket is not None:
                bucket.discard(rec.id)
                if not bucket:
                    self._field_index.pop(key, None)

    def _index_record(self, rec: Record) -> None:
        previous = self._by_id.get(rec.id)
        if previous is not None:
            self._remove_record_indexes(previous)
        self._by_id[rec.id] = rec
        self._by_type.setdefault(rec.type, set()).add(rec.id)
        for field in INDEXED_FIELDS:
            if field in rec.data:
                key = (rec.type, field, self._index_token(rec.data[field]))
                self._field_index.setdefault(key, set()).add(rec.id)

    def _candidate_record_ids(self, type_: str, field_equals: dict[str, Any]) -> set[str] | None:
        buckets: list[set[str]] = []
        for field, value in field_equals.items():
            # Missing optional fields also compare equal to None in the legacy
            # scan API. They are intentionally not indexed, so preserve that
            # behaviour by falling back to the compatible type scan.
            if field not in INDEXED_FIELDS or value is None:
                continue
            bucket = self._field_index.get((type_, field, self._index_token(value)))
            if bucket is None:
                return set()
            buckets.append(bucket)
        if not buckets:
            return None
        smallest = min(buckets, key=len)
        candidates = set(smallest)
        for bucket in buckets:
            if bucket is not smallest:
                candidates.intersection_update(bucket)
                if not candidates:
                    break
        return candidates

    def _persist_snapshot(self) -> None:
        """Synchronous, atomic local checkpoint. Called after every write."""
        tmp_path = SNAPSHOT_PATH + ".tmp"
        payload = {
            "saved_at": time.time(),
            "records": {
                rid: {**rec.to_wire(), "message_id": rec.message_id}
                for rid, rec in self._by_id.items()
            },
        }
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, SNAPSHOT_PATH)
        # Persist the rename itself on Linux filesystems before returning.
        try:
            dir_fd = os.open(SNAPSHOT_DIR, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # Core CRUD
    # ------------------------------------------------------------------
    async def save_record(
        self, type_: str, data: dict[str, Any], status: str = "active", record_id: str | None = None
    ) -> Record:
        """Create a brand-new record and post it to the storage chat."""
        async with self._lock:
            rid = record_id or new_id(type_.lower())
            rec = Record(type=type_, id=rid, version=1, status=status, data=data)
            self._index_record(rec)
            await asyncio.to_thread(self._persist_snapshot)
            self._queue_write(rec)
            return rec

    async def update_record(
        self, record_id: str, data: dict[str, Any] | None = None, status: str | None = None
    ) -> Optional[Record]:
        """
        Idempotent update: bumps version, posts a NEW message (never
        destructive-edits history) so audit history is preserved, and
        updates the index to point at the latest version.
        """
        async with self._lock:
            rec = self._by_id.get(record_id)
            if rec is None:
                return None
            new_rec = Record(
                type=rec.type,
                id=rec.id,
                version=rec.version + 1,
                status=status or rec.status,
                data={**rec.data, **(data or {})},
                created_at=rec.created_at,
            )
            self._index_record(new_rec)
            await asyncio.to_thread(self._persist_snapshot)
            self._queue_write(new_rec)
            return new_rec

    async def get_record(self, record_id: str) -> Optional[Record]:
        return self._by_id.get(record_id)

    async def delete_record(self, record_id: str) -> bool:
        """Hard-deletes a record from the local index/snapshot (the data
        the bot actually reads from — see the module docstring's two-tier
        model). Used by CleanupService to purge old ended giveaways and
        everything tied to them so the index/snapshot don't grow forever.

        Best-effort deletes the corresponding message in the human-
        readable storage chat too, but this is never allowed to block or
        fail the actual deletion — Telegram only lets a bot delete
        channel messages it's an admin of, and only up to Telegram's own
        age limit, so an old audit message may simply outlive the record
        it documented. That's fine: the storage chat is a durable human
        audit trail by design (see module docstring), so it's allowed to
        keep messages the fast index has already purged.

        Returns True if a record was found and removed, False if it
        didn't exist (already deleted, or bad id) — callers should treat
        False as a no-op, not an error.
        """
        async with self._lock:
            rec = self._by_id.pop(record_id, None)
            if rec is None:
                return False
            self._remove_record_indexes(rec)
            await asyncio.to_thread(self._persist_snapshot)
        if rec.message_id is not None:
            try:
                await self.bot.delete_message(chat_id=self.storage_chat_id, message_id=rec.message_id)
            except TelegramError as e:
                logger.info(
                    "Could not delete storage-chat message for %s (message may be too old, "
                    "or the bot has lost admin rights there) — index deletion still stands: %s",
                    record_id, e,
                )
        return True

    async def try_transition(
        self, record_id: str, expected_status: str, new_status: str,
        data: dict[str, Any] | None = None,
    ) -> Optional[Record]:
        """
        Atomic compare-and-swap on a record's status. Only applies the
        transition if the record's CURRENT status still equals
        expected_status at the moment the lock is held — closing the
        check-then-write race where two concurrent callback presses
        (e.g. two admins double-tapping Approve, or a duplicated/retried
        callback) could otherwise both pass a status check before either
        write lands (spec sections 20, 43, 60).

        Returns the updated Record on success, or None if the record was
        missing or had already moved to a different status (i.e. someone
        else won the race, or this is a stale/replayed action).
        """
        async with self._lock:
            rec = self._by_id.get(record_id)
            if rec is None or rec.status != expected_status:
                return None
            new_rec = Record(
                type=rec.type,
                id=rec.id,
                version=rec.version + 1,
                status=new_status,
                data={**rec.data, **(data or {})},
                created_at=rec.created_at,
            )
            self._index_record(new_rec)
            await asyncio.to_thread(self._persist_snapshot)
            self._queue_write(new_rec)
            return new_rec

    async def try_transition_and_adjust_votes(
        self,
        record_id: str,
        expected_status: str,
        new_status: str,
        participant_id: str,
        votes_delta: int,
        data: dict[str, Any] | None = None,
    ) -> tuple[Optional[Record], Optional[Record]]:
        """Atomically transition a VOTE and adjust its participant counter.

        Both record versions are committed in one snapshot while holding the
        storage lock. If persistence fails, both in-memory indexes are rolled
        back before the exception escapes. A missing participant is a no-op:
        never mark a vote deducted/restored without its counter update.
        """
        if record_id == participant_id:
            raise ValueError("vote and participant records must be distinct")

        async with self._lock:
            vote = self._by_id.get(record_id)
            participant = self._by_id.get(participant_id)
            if (
                vote is None
                or vote.type != "VOTE"
                or vote.status != expected_status
                or vote.data.get("participant_id") != participant_id
                or participant is None
                or participant.type != "PARTICIPANT"
            ):
                return None, None

            vote_next = Record(
                type=vote.type,
                id=vote.id,
                version=vote.version + 1,
                status=new_status,
                data={**vote.data, **(data or {})},
                created_at=vote.created_at,
            )
            current_votes = int(participant.data.get("votes", 0) or 0)
            participant_next = Record(
                type=participant.type,
                id=participant.id,
                version=participant.version + 1,
                status=participant.status,
                data={**participant.data, "votes": max(0, current_votes + int(votes_delta))},
                created_at=participant.created_at,
            )

            self._index_record(vote_next)
            self._index_record(participant_next)
            try:
                await asyncio.to_thread(self._persist_snapshot)
            except Exception:
                self._index_record(vote)
                self._index_record(participant)
                raise

            self._queue_write(vote_next)
            self._queue_write(participant_next)
            return vote_next, participant_next

    async def adjust_participant_votes(self, participant_id: str, delta: int) -> Optional[Record]:
        """Atomically apply a vote delta to one participant's stored counter."""
        async with self._lock:
            participant = self._by_id.get(participant_id)
            if participant is None or participant.type != "PARTICIPANT":
                return None

            current_votes = int(participant.data.get("votes", 0) or 0)
            updated = Record(
                type=participant.type,
                id=participant.id,
                version=participant.version + 1,
                status=participant.status,
                data={**participant.data, "votes": max(0, current_votes + int(delta))},
                created_at=participant.created_at,
            )
            self._index_record(updated)
            try:
                await asyncio.to_thread(self._persist_snapshot)
            except Exception:
                self._index_record(participant)
                raise

            self._queue_write(updated)
            return updated

    async def save_if_unique(
        self, type_: str, unique_fields: dict[str, Any], data: dict[str, Any], status: str = "active",
    ) -> tuple[Record, bool]:
        """
        Atomic find-or-create: checks whether a record of this type already
        matches unique_fields and, if not, creates one — all under a single
        lock acquisition, so two near-simultaneous requests for the same
        unique key (e.g. the same voter double-tapping Vote) cannot both
        pass the "does this exist yet" check before either has written
        (spec section 20: "only the legitimate single vote should be
        recorded" under near-simultaneous requests).

        Returns (record, created) — created=False means an existing
        matching record was returned instead of creating a new one.
        """
        async with self._lock:
            candidates = self._candidate_record_ids(type_, unique_fields)
            if candidates is None:
                candidates = self._by_type.get(type_, set())
            for rid in candidates:
                rec = self._by_id[rid]
                if all(rec.data.get(k) == v for k, v in unique_fields.items()):
                    return rec, False
            rid = new_id(type_.lower())
            rec = Record(type=type_, id=rid, version=1, status=status, data=data)
            self._index_record(rec)
            await asyncio.to_thread(self._persist_snapshot)
            self._queue_write(rec)
            return rec, True

    async def cast_or_switch_single_vote(
        self,
        giveaway_id: str,
        participant_id: str,
        voter_id: int,
        data: dict[str, Any],
    ) -> tuple[Optional[Record], str, str | None]:
        """Atomically create, restore, or switch a single active campaign vote.

        The vote record keeps one stable ID. A switch creates a new immutable
        storage-chat version of that record and adjusts both participant
        counters in the same snapshot commit. Outcomes are: created, switched,
        restored, duplicate, conflict, and invalid_participant.
        """
        async with self._lock:
            target = self._by_id.get(participant_id)
            if (
                target is None
                or target.type != "PARTICIPANT"
                or target.data.get("giveaway_id") != giveaway_id
                or target.status != "approved"
                or target.data.get("disqualified")
            ):
                return None, "invalid_participant", None

            fields = {"giveaway_id": giveaway_id, "voter_id": int(voter_id)}
            candidate_ids = self._candidate_record_ids("VOTE", fields)
            if candidate_ids is None:
                candidate_ids = set(self._by_type.get("VOTE", set()))
            matches = [
                self._by_id[rid]
                for rid in candidate_ids
                if rid in self._by_id
                and self._by_id[rid].type == "VOTE"
                and all(self._by_id[rid].data.get(key) == value for key, value in fields.items())
            ]
            if len(matches) > 1:
                # A single-vote campaign should have one record per voter.
                # Do not guess which of multiple historical records is authoritative.
                return None, "conflict", None

            existing = matches[0] if matches else None
            if existing is not None and existing.status not in {"valid", "deducted"}:
                return None, "conflict", None
            if existing is None:
                vote = Record(
                    type="VOTE",
                    id=new_id("vote"),
                    version=1,
                    status="valid",
                    data={**data, "giveaway_id": giveaway_id, "participant_id": participant_id,
                          "voter_id": int(voter_id), "last_vote_action": "created"},
                )
                current = int(target.data.get("votes", 0) or 0)
                target_next = Record(
                    type=target.type,
                    id=target.id,
                    version=target.version + 1,
                    status=target.status,
                    data={**target.data, "votes": max(0, current + 1)},
                    created_at=target.created_at,
                )
                self._index_record(vote)
                self._index_record(target_next)
                try:
                    await asyncio.to_thread(self._persist_snapshot)
                except Exception:
                    self._remove_record_indexes(vote)
                    self._by_id.pop(vote.id, None)
                    self._index_record(target)
                    raise
                self._queue_write(vote)
                self._queue_write(target_next)
                return vote, "created", None

            old_participant_id = str(existing.data.get("participant_id") or "")
            was_counted = existing.status == "valid"

            if old_participant_id == participant_id and was_counted:
                return existing, "duplicate", None

            old_participant = self._by_id.get(old_participant_id)
            if old_participant_id != participant_id and (
                old_participant is None
                or old_participant.type != "PARTICIPANT"
                or old_participant.data.get("giveaway_id") != giveaway_id
            ):
                return None, "invalid_participant", None

            if old_participant_id == participant_id:
                # A membership-deducted vote can be restored by a fresh,
                # successful vote confirmation for that same contestant.
                now = time.time()
                vote_next = Record(
                    type=existing.type,
                    id=existing.id,
                    version=existing.version + 1,
                    status="valid",
                    data={
                        **existing.data,
                        **data,
                        "giveaway_id": giveaway_id,
                        "participant_id": participant_id,
                        "voter_id": int(voter_id),
                        "last_vote_action": "restored",
                        "last_switch_from_participant_id": None,
                        "restored_at": now,
                    },
                    created_at=existing.created_at,
                )
                current = int(target.data.get("votes", 0) or 0)
                target_next = Record(
                    type=target.type,
                    id=target.id,
                    version=target.version + 1,
                    status=target.status,
                    data={**target.data, "votes": max(0, current + 1)},
                    created_at=target.created_at,
                )
                self._index_record(vote_next)
                self._index_record(target_next)
                try:
                    await asyncio.to_thread(self._persist_snapshot)
                except Exception:
                    self._index_record(existing)
                    self._index_record(target)
                    raise
                self._queue_write(vote_next)
                self._queue_write(target_next)
                return vote_next, "restored", None

            # A different contestant was selected. Subtract the previous
            # vote only when it was still counted; membership-deducted votes
            # have already been removed from the old contestant's total.
            old_current = int(old_participant.data.get("votes", 0) or 0)
            new_current = int(target.data.get("votes", 0) or 0)
            old_delta = -1 if was_counted else 0
            now = time.time()
            vote_next = Record(
                type=existing.type,
                id=existing.id,
                version=existing.version + 1,
                status="valid",
                data={
                    **existing.data,
                    **data,
                    "giveaway_id": giveaway_id,
                    "participant_id": participant_id,
                    "voter_id": int(voter_id),
                    "last_vote_action": "switched",
                    "last_switch_from_participant_id": old_participant_id,
                    "last_switch_at": now,
                    "switch_count": int(existing.data.get("switch_count", 0) or 0) + 1,
                },
                created_at=existing.created_at,
            )
            old_next = Record(
                type=old_participant.type,
                id=old_participant.id,
                version=old_participant.version + 1,
                status=old_participant.status,
                data={**old_participant.data, "votes": max(0, old_current + old_delta)},
                created_at=old_participant.created_at,
            )
            new_next = Record(
                type=target.type,
                id=target.id,
                version=target.version + 1,
                status=target.status,
                data={**target.data, "votes": max(0, new_current + 1)},
                created_at=target.created_at,
            )

            self._index_record(vote_next)
            self._index_record(old_next)
            self._index_record(new_next)
            try:
                await asyncio.to_thread(self._persist_snapshot)
            except Exception:
                self._index_record(existing)
                self._index_record(old_participant)
                self._index_record(target)
                raise

            self._queue_write(vote_next)
            self._queue_write(old_next)
            self._queue_write(new_next)
            return vote_next, "switched", old_participant_id

    async def save_giveaway_if_channel_available(
        self, data: dict[str, Any], status: str = "ACTIVE",
    ) -> tuple[Record, bool, bool]:
        """
        Atomically create a giveaway only when its destination has no active one.

        The same creation_key always returns its original record (safe retry).
        Otherwise, an active campaign on the same channel is returned as a
        conflict. The scan intentionally checks legacy ACTIVE records too,
        which may not have any newer index fields.
        """
        channel_id = data.get("channel_id")
        creation_key = str(data.get("creation_key") or "").strip()
        active_states = {"ACTIVE", "RUNNING", "OPEN"}

        async with self._lock:
            giveaway_ids = self._by_type.get("GIVEAWAY", set())

            # Idempotency takes precedence over channel conflict. A retried
            # wizard must receive the record it already committed.
            if creation_key:
                for rid in giveaway_ids:
                    existing = self._by_id[rid]
                    if str(existing.data.get("creation_key") or "") == creation_key:
                        return existing, False, False

            # Check both status and data state for old/new record formats.
            for rid in giveaway_ids:
                existing = self._by_id[rid]
                record_status = str(existing.status or "").upper()
                record_state = str(existing.data.get("state") or existing.status or "").upper()
                existing_channel_id = existing.data.get("channel_id")
                same_channel = (
                    existing_channel_id is not None
                    and channel_id is not None
                    and str(existing_channel_id).strip() == str(channel_id).strip()
                )
                if (
                    same_channel
                    and record_status in active_states
                    and record_state in active_states
                ):
                    return existing, False, True

            rid = new_id("giveaway")
            rec = Record(type="GIVEAWAY", id=rid, version=1, status=status, data=data)
            self._index_record(rec)
            try:
                await asyncio.to_thread(self._persist_snapshot)
            except Exception:
                self._remove_record_indexes(rec)
                self._by_id.pop(rid, None)
                raise
            self._queue_write(rec)
            return rec, True, False

    async def list_records(self, type_: str, status: str | None = None) -> list[Record]:
        ids = self._by_type.get(type_, set())
        recs = [self._by_id[i] for i in ids]
        if status:
            recs = [r for r in recs if r.status == status]
        return sorted(recs, key=lambda r: r.created_at)

    async def find_records(
        self, type_: str, field_equals: dict[str, Any], *, limit: int | None = None
    ) -> list[Record]:
        """Find with indexed scalar fields; fall back to a type scan when needed."""
        candidates = self._candidate_record_ids(type_, field_equals)
        if candidates is None:
            candidates = self._by_type.get(type_, set())
        results = [
            self._by_id[rid]
            for rid in candidates
            if rid in self._by_id
            and all(self._by_id[rid].data.get(key) == value for key, value in field_equals.items())
        ]
        results.sort(key=lambda record: record.created_at)
        return results[:limit] if limit is not None else results

    async def search_records(self, type_: str, predicate) -> list[Record]:
        """predicate: Callable[[Record], bool]"""
        return [r for r in await self.list_records(type_) if predicate(r)]

    async def append_event(self, type_: str, data: dict[str, Any]) -> Record:
        """For append-only logs (audit events, vote events). Always a new record."""
        return await self.save_record(type_, data, status="logged")

    async def create_version(self, record_id: str, data: dict[str, Any]) -> Optional[Record]:
        """Explicit alias of update_record for callers that want to be explicit."""
        return await self.update_record(record_id, data=data)

    async def recover_record(self, record_id: str) -> Optional[Record]:
        """
        Attempt to recover a record the in-memory index has lost track of.
        Since content re-fetch by message_id is not possible via Bot API
        (see module docstring), recovery is limited to what's still in the
        local snapshot on disk. Returns None if truly gone.
        """
        if record_id in self._by_id:
            return self._by_id[record_id]
        if os.path.exists(SNAPSHOT_PATH):
            try:
                with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                payload = raw.get("records", {}).get(record_id)
                if payload:
                    rec = Record.from_wire(payload, message_id=payload.get("message_id"))
                    self._index_record(rec)
                    return rec
            except Exception:
                pass
        return None

    async def merge_snapshot_records(self, incoming_records: dict[str, Any]) -> dict[str, Any]:
        """Merge a validated legacy snapshot without replacing live data.

        Current active giveaway records and their existing/missing child
        records are never changed by historical imports. A legacy giveaway
        that was active only on the expired VPS is imported as ENDED with its
        original state retained in metadata, so it cannot unexpectedly resume.
        """
        if not isinstance(incoming_records, dict):
            raise ValueError("Bulk snapshot records must be a dictionary")

        parsed: dict[str, Record] = {}
        invalid = 0
        for record_id, payload in incoming_records.items():
            try:
                if not isinstance(payload, dict):
                    raise ValueError("record envelope is not an object")
                record = Record.from_wire(payload, message_id=payload.get("message_id"))
                if not record.id or str(record.id) != str(record_id) or not record.type:
                    raise ValueError("record envelope does not match its dictionary key")
                if not isinstance(record.data, dict):
                    raise ValueError("record data must be an object")
                int(record.version)
                float(record.updated_at or 0)
                parsed[str(record_id)] = record
            except Exception as exc:
                invalid += 1
                raise ValueError(
                    f"Bulk snapshot contains an invalid record ({str(record_id)[:80]}): {type(exc).__name__}"
                ) from exc

        async with self._lock:
            original_records = dict(self._by_id)
            active_giveaway_ids = {
                record.id
                for record in original_records.values()
                if record.type == "GIVEAWAY"
                and str(record.data.get("state") or record.status).upper() in {"ACTIVE", "RUNNING", "OPEN"}
            }
            tracked_by_chat = {
                str(record.data.get("chat_id")): record
                for record in original_records.values()
                if record.type == "TRACKED_CHAT" and record.data.get("chat_id") is not None
            }

            additions: list[Record] = []
            updates: list[Record] = []
            unchanged = 0
            protected = 0
            conflicts = 0
            archived_legacy_active_giveaways = 0

            for record_id, incoming in parsed.items():
                current = original_records.get(record_id)
                # The MTProto scan creates deterministic IDs. Reuse the
                # existing TRACKED_CHAT record for a chat instead of creating
                # a duplicate row for the same Telegram chat ID.
                if current is None and incoming.type == "TRACKED_CHAT":
                    current = tracked_by_chat.get(str(incoming.data.get("chat_id") or ""))

                incoming_state = str(
                    incoming.data.get("state") or incoming.status
                ).upper()
                incoming_giveaway_id = (
                    incoming.id if incoming.type == "GIVEAWAY"
                    else str(incoming.data.get("giveaway_id") or "")
                )

                if incoming_giveaway_id in active_giveaway_ids:
                    # Includes children absent from Railway: do not reinsert
                    # old participants/votes into an active live campaign.
                    if current is None or (
                        current.type == "GIVEAWAY" and current.id in active_giveaway_ids
                    ) or str(current.data.get("giveaway_id") or "") in active_giveaway_ids:
                        protected += 1
                        continue

                if current is None:
                    if incoming.type == "GIVEAWAY" and incoming_state in {"ACTIVE", "RUNNING", "OPEN"}:
                        # Preserve the old campaign and its records as history,
                        # but never let an expired VPS campaign resume on Railway.
                        archived_data = {
                            **incoming.data,
                            "legacy_original_state": incoming.data.get("state") or incoming.status,
                            "state": "ENDED",
                            "legacy_imported_as_historical": True,
                        }
                        incoming = Record(
                            type=incoming.type,
                            id=incoming.id,
                            version=incoming.version,
                            status="ENDED",
                            data=archived_data,
                            created_at=incoming.created_at,
                            updated_at=incoming.updated_at,
                            message_id=incoming.message_id,
                        )
                        archived_legacy_active_giveaways += 1
                    additions.append(incoming)
                    if incoming.type == "TRACKED_CHAT":
                        tracked_by_chat[str(incoming.data.get("chat_id") or "")] = incoming
                    continue

                if current.type != incoming.type:
                    conflicts += 1
                    continue

                if current.type == "GIVEAWAY":
                    current_state = str(
                        current.data.get("state") or current.status
                    ).upper()
                    if current.id in active_giveaway_ids:
                        protected += 1
                        continue
                    if incoming_state in {"ACTIVE", "RUNNING", "OPEN"} and current_state not in {"ACTIVE", "RUNNING", "OPEN"}:
                        # A historical snapshot must never reactivate a campaign
                        # that Railway has already paused or ended.
                        unchanged += 1
                        continue
                if str(current.data.get("giveaway_id") or "") in active_giveaway_ids:
                    protected += 1
                    continue

                try:
                    current_rank = (int(current.version), float(current.updated_at or 0))
                    incoming_rank = (int(incoming.version), float(incoming.updated_at or 0))
                except (TypeError, ValueError):
                    conflicts += 1
                    continue
                if incoming_rank > current_rank:
                    if incoming.id != current.id:
                        incoming = Record(
                            type=incoming.type,
                            id=current.id,
                            version=max(int(current.version) + 1, int(incoming.version)),
                            status=incoming.status,
                            data=incoming.data,
                            created_at=current.created_at,
                            updated_at=incoming.updated_at,
                            message_id=incoming.message_id,
                        )
                    updates.append(incoming)
                    if incoming.type == "TRACKED_CHAT":
                        tracked_by_chat[str(incoming.data.get("chat_id") or "")] = incoming
                else:
                    unchanged += 1

            changed = bool(additions or updates)
            preserved_path = None
            if changed and os.path.exists(SNAPSHOT_PATH):
                stamp = int(time.time())
                preserved_path = SNAPSHOT_PATH.replace(
                    ".json", f".pre_bulk_merge_{stamp}.json"
                )
                with open(SNAPSHOT_PATH, "rb") as source, open(preserved_path, "wb") as target:
                    target.write(source.read())
                    target.flush()
                    os.fsync(target.fileno())
                os.chmod(preserved_path, 0o600)

            try:
                for record in additions:
                    self._index_record(record)
                for record in updates:
                    self._index_record(record)
                if changed:
                    await asyncio.to_thread(self._persist_snapshot)
            except Exception:
                self._by_id.clear()
                self._by_type.clear()
                self._field_index.clear()
                for record in original_records.values():
                    self._index_record(record)
                if preserved_path and os.path.exists(preserved_path):
                    try:
                        os.replace(preserved_path, SNAPSHOT_PATH)
                    except OSError:
                        logger.exception("Could not roll back the snapshot after a failed bulk merge")
                raise

            return {
                "source_records": len(incoming_records),
                "added": len(additions),
                "updated": len(updates),
                "unchanged": unchanged,
                "protected_active_giveaway_records": protected,
                "archived_legacy_active_giveaways": archived_legacy_active_giveaways,
                "type_conflicts": conflicts,
                "invalid": invalid,
                "preserved_snapshot": preserved_path,
            }

    # ------------------------------------------------------------------
    # Telegram write path
    # ------------------------------------------------------------------
    def _queue_write(self, rec: Record) -> None:
        """Queue a best-effort Telegram mirror without unbounded memory growth.

        The local snapshot remains authoritative. If Telegram cannot drain the
        bounded mirror queue, count the skipped mirror and report DEGRADED
        health rather than blocking or crashing a vote handler.
        """
        # Queue an immutable version snapshot. Records are replaced on update,
        # but the payload can still contain nested mutable values; a deep copy
        # keeps audit versions ordered and prevents later mutations rewriting
        # an already-enqueued historical event.
        queued_record = Record.from_wire(copy.deepcopy(rec.to_wire()), message_id=rec.message_id)
        try:
            self._write_queue.put_nowait(queued_record)
        except asyncio.QueueFull:
            self._dropped_writes += 1
            self._last_write_error = "Telegram audit queue is full; local record remains saved"
            logger.warning("Telegram audit mirror queue full; skipped %s/%s", rec.type, rec.id)
            return
        self._pending_writes += 1

    async def _writer_loop(self) -> None:
        """Drain the bounded audit mirror queue without one failure killing it."""
        while True:
            rec = await self._write_queue.get()
            sent = False
            last_error: Exception | None = None
            try:
                for attempt in range(3):
                    try:
                        await self._send_to_telegram(rec)
                        sent = True
                        break
                    except RetryAfter as exc:
                        last_error = exc
                        if attempt < 2:
                            await asyncio.sleep(min(float(exc.retry_after) + 0.25, 60.0))
                    except Exception as exc:
                        last_error = exc
                        if attempt < 2:
                            await asyncio.sleep(1.5 * (attempt + 1))
                if sent and rec.message_id is not None:
                    async with self._lock:
                        current = self._by_id.get(rec.id)
                        if current is not None and current.version == rec.version:
                            current.message_id = rec.message_id
                            await asyncio.to_thread(self._persist_snapshot)
                elif last_error is not None:
                    self._write_failures += 1
                    self._last_write_error = str(last_error)
                    logger.error("Telegram audit mirror failed for %s after retries: %s", rec.id, last_error)
            except asyncio.CancelledError:
                raise
            except Exception:
                self._write_failures += 1
                logger.exception("Unexpected Telegram audit writer failure for %s", rec.id)
            finally:
                self._pending_writes = max(0, self._pending_writes - 1)
                self._write_queue.task_done()

    async def _send_to_telegram(self, rec: Record) -> None:
        text = self._format_message(rec)
        msg = await self.bot.send_message(
            chat_id=self.storage_chat_id,
            text=text,
            parse_mode="HTML",
        )
        rec.message_id = msg.message_id
        self._last_write_ok = time.time()
        self._write_failures = 0

    @staticmethod
    def _format_message(rec: Record) -> str:
        body = json.dumps(rec.to_wire(), ensure_ascii=False, indent=2, default=str)
        return (
            f"<b>STORAGE_RECORD</b>\n"
            f"TYPE: {rec.type}\n"
            f"ID: {rec.id}\n"
            f"VERSION: {rec.version}\n\n"
            f"<pre>{_escape_html(body)}</pre>"
        )

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------
    def health(self) -> dict[str, Any]:
        return {
            "records": len(self._by_id),
            "last_write_ok": self._last_write_ok,
            "last_write_error": self._last_write_error,
            "consecutive_failures": self._write_failures,
            "pending_writes": self._pending_writes,
            "audit_queue_capacity": self._write_queue.maxsize,
            "dropped_audit_mirrors": self._dropped_writes,
            "status": "ONLINE" if self._write_failures == 0 and self._dropped_writes == 0 else "DEGRADED",
        }


def _escape_html(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
