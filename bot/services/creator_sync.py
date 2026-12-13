"""Durable Bot-to-Creator event outbox.

The Bot remains authoritative for votes/campaigns. Creator API outages never
block vote commits; event payloads are queued in local SQLite and retried.
"""
from __future__ import annotations
import asyncio
import json
import logging
import sqlite3
import time
import uuid
from pathlib import Path
import httpx

logger = logging.getLogger("creator_sync")


class CreatorSyncService:
    def __init__(self, api_url: str = "", ingest_key: str = "", db_path: str = "runtime_cache/creator_outbox.sqlite3"):
        self.api_url = (api_url or "").rstrip("/")
        self.ingest_key = ingest_key or ""
        self.db_path = db_path
        self._conn: sqlite3.Connection | None = None
        self._flush_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    @property
    def enabled(self) -> bool:
        return bool(self.api_url and self.ingest_key)

    async def start(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS outbox (
                id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at REAL NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at REAL NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT ''
            )
        """)
        self._conn.commit()
        self._stop.clear()

    async def close(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _enqueue(self, event_type: str, payload: dict) -> str | None:
        if self._conn is None or not self.enabled:
            return None
        event_id = uuid.uuid4().hex
        self._conn.execute(
            "INSERT INTO outbox(id,event_type,payload,created_at) VALUES(?,?,?,?)",
            (event_id, event_type, json.dumps(payload, ensure_ascii=False, default=str), time.time()),
        )
        self._conn.commit()
        return event_id

    async def enqueue_giveaway(self, record, user, bot_username: str, channel=None):
        return self._enqueue("giveaway.upsert", {
            "giveaway_id": record.id, "host_id": int(user.id),
            "host_username": getattr(user, "username", None),
            "host_name": getattr(user, "full_name", getattr(user, "first_name", "")),
            "title": record.data.get("title", ""), "description": record.data.get("description", ""),
            "prize": record.data.get("prize", ""), "channel_id": record.data.get("channel_id"),
            "channel_title": getattr(channel, "title", None),
            "channel_username": getattr(channel, "username", None),
            "required_channels": record.data.get("required_channels", []),
            "multi_vote_enabled": bool(record.data.get("multi_vote_enabled", True)),
            "start_time": record.data.get("start_time"), "end_time": record.data.get("end_time"),
            "state": record.data.get("state", "ACTIVE"),
            "max_winners": record.data.get("max_winners", 1),
        })

    async def enqueue_participant(self, giveaway_id: str, record, user, status: str):
        return self._enqueue("participant.upsert", {
            "participant_id": record.id, "giveaway_id": giveaway_id,
            "telegram_id": int(user.id), "username": getattr(user, "username", None),
            "display_name": record.data.get("name", ""), "status": status,
            "votes": int(record.data.get("votes", 0)),
        })

    async def enqueue_vote_details(self, giveaway_id: str, participant, user, vote_id: str):
        return self._enqueue("vote.created", {
            "vote_id": vote_id, "giveaway_id": giveaway_id,
            "participant_id": participant.id, "voter_id": int(user.id),
            "voter_name": getattr(user, "full_name", ""), "voter_username": getattr(user, "username", None),
            "created_at": time.time(),
        })

    async def enqueue_channel(self, user, record, action: str):
        return self._enqueue("channel.changed", {
            "channel_record_id": record.id, "owner_id": int(user.id),
            "chat_id": record.data.get("chat_id"), "title": record.data.get("title", ""),
            "username": record.data.get("username"), "action": action,
            "status": record.status,
        })

    async def enqueue_results(self, giveaway_id: str, participants, winner_ids: set[str]):
        return self._enqueue("giveaway.results", {
            "giveaway_id": giveaway_id,
            "participants": [
                {"participant_id": p.id, "status": p.status, "votes": int(p.data.get("votes", 0)),
                 "winner": str(p.id) in winner_ids}
                for p in participants
            ],
        })

    async def enqueue_giveaway_state(self, record, bot=None):
        if record is None:
            return None
        return self._enqueue("giveaway.state", {
            "giveaway_id": record.id, "state": record.data.get("state", record.status),
            "ended_at": record.data.get("ended_at"), "ended_reason": record.data.get("ended_reason"),
        })

    async def flush_pending(self, limit: int = 50) -> int:
        if not self.enabled or self._conn is None:
            return 0
        async with self._flush_lock:
            rows = self._conn.execute(
                "SELECT id,event_type,payload,attempts FROM outbox WHERE next_attempt_at<=? ORDER BY created_at LIMIT ?",
                (time.time(), limit),
            ).fetchall()
            delivered = 0
            async with httpx.AsyncClient(timeout=12.0) as client:
                for event_id, event_type, payload, attempts in rows:
                    try:
                        response = await client.post(
                            f"{self.api_url}/internal/events",
                            headers={"Authorization": f"Bearer {self.ingest_key}", "Idempotency-Key": event_id},
                            json={"event_id": event_id, "event_type": event_type, "payload": json.loads(payload)},
                        )
                        response.raise_for_status()
                        self._conn.execute("DELETE FROM outbox WHERE id=?", (event_id,))
                        delivered += 1
                    except Exception as exc:
                        delay = min(3600, 5 * (2 ** min(int(attempts), 9)))
                        self._conn.execute(
                            "UPDATE outbox SET attempts=attempts+1,next_attempt_at=?,last_error=? WHERE id=?",
                            (time.time() + delay, type(exc).__name__, event_id),
                        )
                        logger.warning("Creator event %s deferred (%s)", event_type, type(exc).__name__)
                    self._conn.commit()
            return delivered
