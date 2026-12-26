"""Durable, non-blocking projection sync from the Telegram bot to Creator API.

The bot's existing TelegramStorage remains authoritative. This outbox only
projects committed events to the Mini App database and retries after outages.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class CreatorSyncService:
    def __init__(self, api_url: str, ingest_key: str, db_path: str) -> None:
        self.api_url = (api_url or "").rstrip("/")
        self.ingest_key = ingest_key or ""
        self.db_path = Path(db_path)
        self.enabled = bool(self.api_url and self.ingest_key)
        self._client: httpx.AsyncClient | None = None
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def _connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("""
            CREATE TABLE IF NOT EXISTS creator_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                path TEXT NOT NULL,
                payload TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at REAL NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                sent_at REAL,
                last_error TEXT,
                discarded_at REAL
            )
        """)
        columns = {row[1] for row in db.execute("PRAGMA table_info(creator_outbox)").fetchall()}
        if "discarded_at" not in columns:
            db.execute("ALTER TABLE creator_outbox ADD COLUMN discarded_at REAL")
        db.execute("CREATE INDEX IF NOT EXISTS idx_creator_outbox_pending_v2 ON creator_outbox(sent_at,discarded_at,next_attempt_at,id)")
        db.commit()
        return db

    async def start(self) -> None:
        if not self.enabled:
            logger.info("Creator sync disabled: CREATOR_API_URL or CREATOR_EVENT_INGEST_KEY is not set")
            return
        await asyncio.to_thread(lambda: self._connect().close())
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=3.0))
        self._task = asyncio.create_task(self._run(), name="creator-outbox-worker")
        logger.info("Creator sync outbox started")

    async def close(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self._client:
            await self._client.aclose()
            self._client = None

    async def enqueue(self, path: str, payload: dict[str, Any], event_id: str | None = None) -> None:
        if not self.enabled:
            return
        event_id = event_id or uuid.uuid4().hex
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        def write():
            db = self._connect()
            try:
                db.execute(
                    "INSERT OR IGNORE INTO creator_outbox(event_id,path,payload,created_at) VALUES(?,?,?,?)",
                    (event_id, path, serialized, time.time()),
                )
                db.commit()
            finally:
                db.close()
        await asyncio.to_thread(write)

    async def enqueue_premium_access(
        self,
        telegram_user_id: int,
        expires_at: float | None,
        first_name: str = "Telegram user",
        username: str | None = None,
    ) -> None:
        """Project the Bot's authoritative Premium entitlement into Creator.

        The Bot Premium service remains the source of truth. This event is
        durable/retried by the existing outbox; it never carries a bot token.
        """
        from datetime import datetime, timezone

        expiry_iso = (
            datetime.fromtimestamp(float(expires_at), timezone.utc).isoformat()
            if expires_at is not None else None
        )
        # Every grant/revoke/expiry event needs its own durable outbox ID.
        # Repeated revoke events must not collide with an earlier delivered
        # "revoked" event after an intervening re-grant.
        await self.enqueue(
            f"/api/internal/users/{int(telegram_user_id)}/premium",
            {
                "telegram_user_id": str(int(telegram_user_id)),
                "premium_until": expiry_iso,
                "first_name": str(first_name or "Telegram user")[:80],
                "username": str(username or "")[:64] or None,
            },
        )

    async def enqueue_giveaway(self, rec, host, bot_username: str, channel=None) -> None:
        data = rec.data
        channel_id = data.get("channel_id")
        channel_username = getattr(channel, "username", None) or data.get("channel_username") or ""
        channel_title = getattr(channel, "title", None) or data.get("channel_title") or ""
        await self.enqueue(
            f"/api/internal/giveaways/{rec.id}",
            {
                "host_telegram_user_id": str(host.id),
                "host_first_name": str(getattr(host, "first_name", "Telegram creator") or "Telegram creator")[:80],
                "host_username": getattr(host, "username", None),
                "bot_username": str(bot_username or ""),
                "channel_id": str(channel_id or ""),
                "channel_username": str(channel_username or "").lstrip("@"),
                "channel_title": str(channel_title or "")[:160],
                "title": str(data.get("title") or "Giveaway")[:100],
                "description": str(data.get("description") or "")[:600],
                "prize_label": str(data.get("prize") or "")[:100],
                "ends_at": (
                    __import__("datetime").datetime.fromtimestamp(float(data.get("end_time")), __import__("datetime").timezone.utc).isoformat()
                    if data.get("end_time") else ""
                ),
                "status": str(data.get("state") or "ACTIVE").lower(),
                "discoverable": bool(data.get("discoverable", True)),
                "multi_vote_enabled": bool(data.get("multi_vote_enabled", True)),
                "allow_self_vote": bool(data.get("allow_self_vote", False)),
                "max_winners": max(1, min(100, int(data.get("max_winners", 1) or 1))),
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(getattr(rec, "created_at", time.time()) or time.time())),
            },
        )

    async def enqueue_giveaway_state(self, rec, bot, records=None) -> None:
        """Re-project a campaign after a state transition or startup reconciliation."""
        from types import SimpleNamespace
        host_id = rec.data.get("host_id")
        if not host_id:
            return
        first_name, username = "Telegram creator", None
        if records is not None:
            try:
                profile = await records.find_one("BOT_USER", user_id=int(host_id))
                if profile is not None:
                    first_name = str(profile.data.get("first_name") or first_name)
                    username = profile.data.get("username")
            except Exception:
                logger.warning("Could not load host profile for giveaway projection.")
        host = SimpleNamespace(id=host_id, first_name=first_name, username=username)
        channel = None
        try:
            channel = await bot.get_chat(rec.data.get("channel_id"))
        except Exception:
            pass
        await self.enqueue_giveaway(rec, host, getattr(bot, "username", "") or "", channel=channel)

    async def enqueue_participant(self, giveaway_id: str, rec, user, status: str) -> None:
        moderation = {
            "approved": "approved",
            "pending_review": "manual_review",
            "rejected": "rejected",
            "severe_rejected": "rejected",
        }.get(status, "pending")
        safe_name = str(rec.data.get("name") or "Participant")
        if moderation != "approved":
            safe_name = "Hidden participant"
        outcome = "disqualified" if moderation == "rejected" else "pending"
        await self.enqueue(
            f"/api/internal/giveaways/{giveaway_id}/participants",
            {
                "telegram_user_id": str(user.id),
                "display_name": safe_name[:100],
                "username": getattr(user, "username", None),
                "profile_photo_url": None,
                "outcome": outcome,
                "eligible_voter_count": None,
                "name_moderation_status": moderation,
                "is_disqualified": bool(rec.data.get("disqualified", False)),
            },
            event_id=(
                f"participant:{giveaway_id}:{rec.id}:"
                f"{int(getattr(rec, 'version', 1) or 1)}:{moderation}"
            ),
        )


    async def enqueue_giveaway_snapshot(self, rec, bot, records) -> dict[str, int]:
        """Rebuild one Creator campaign projection from authoritative Bot records.

        Ordering is intentional: campaign first, then participant rows, then
        authoritative aggregate vote totals, then valid named vote details.
        Event IDs are stable so a restart/retry cannot duplicate vote history.
        """
        from types import SimpleNamespace

        giveaway_id = str(rec.id)
        await self.enqueue_giveaway_state(rec, bot, records=records)

        participant_records = await records.find("PARTICIPANT", giveaway_id=giveaway_id)
        participant_by_record_id = {}
        approved_participant_ids = set()
        participant_count = 0
        snapshot_count = 0

        for participant in sorted(participant_records, key=lambda item: (item.created_at, item.id)):
            raw_telegram_id = participant.data.get("telegram_id")
            try:
                telegram_id = int(raw_telegram_id)
            except (TypeError, ValueError):
                continue
            if telegram_id <= 0:
                continue

            user = SimpleNamespace(
                id=telegram_id,
                username=participant.data.get("username"),
                full_name=str(participant.data.get("name") or ""),
            )
            await self.enqueue_participant(
                giveaway_id, participant, user, str(participant.status or "pending_review")
            )
            participant_by_record_id[str(participant.id)] = participant
            participant_count += 1

            # The Bot's stored aggregate is authoritative. It includes normal,
            # manual, restored and membership-deducted vote changes.
            await self.enqueue_participant_snapshot(giveaway_id, participant)
            snapshot_count += 1

            if participant.status == "approved" and not participant.data.get("disqualified"):
                approved_participant_ids.add(str(participant.id))

        vote_records = await records.find("VOTE", giveaway_id=giveaway_id)
        vote_count = 0
        for vote in sorted(vote_records, key=lambda item: (item.created_at, item.id)):
            if vote.status != "valid":
                continue
            participant_id = str(vote.data.get("participant_id") or "")
            participant = participant_by_record_id.get(participant_id)
            if participant is None or participant_id not in approved_participant_ids:
                continue
            try:
                voter_id = int(vote.data.get("voter_id"))
            except (TypeError, ValueError):
                continue
            if voter_id <= 0:
                continue

            voter = SimpleNamespace(
                id=voter_id,
                full_name=str(vote.data.get("voter_name") or ""),
                username=vote.data.get("voter_username"),
            )
            # Use a distinct idempotency namespace for reconciliation.
            # A live vote may already have a normal outbox row keyed by vote.id;
            # INSERT OR IGNORE would otherwise skip the recovery replay even
            # when an earlier attempt was never delivered. Creator's own
            # unique-voter guard makes this replay safe if the vote is present.
            await self.enqueue_vote_details(
                giveaway_id, participant, voter,
                vote_id=f"creator-history:{vote.id}",
            )
            vote_count += 1

        return {
            "participants": participant_count,
            "vote_snapshots": snapshot_count,
            "vote_details": vote_count,
        }

    async def enqueue_channel(self, owner, rec, status: str = "connected") -> None:
        data = rec.data
        chat_id = data.get("chat_id")
        if chat_id is None:
            return
        await self.enqueue(
            "/api/internal/channels",
            {
                "channel_record_id": str(rec.id),
                "owner_telegram_user_id": str(owner.id),
                "owner_first_name": str(getattr(owner, "first_name", "Telegram creator") or "Telegram creator")[:80],
                "owner_username": getattr(owner, "username", None),
                "chat_id": str(chat_id),
                "username": data.get("username"),
                "title": str(data.get("title") or data.get("username") or chat_id)[:160],
                "chat_type": "channel",
                "status": "removed" if status == "removed" else "connected",
            },
            event_id=f"channel:{rec.id}:{status}:{int(time.time())}",
        )


    async def enqueue_tracked_chat(self, rec) -> None:
        """Project a Bot-observed group/channel and its current Bot permissions."""
        data = rec.data
        chat_id = str(data.get("chat_id") or "")
        chat_type = str(data.get("chat_type") or "group")
        # Creator indexes groups/channels only. Private DM membership updates
        # are normal Bot user activity and are not tracked-chat resources.
        if not chat_id or chat_type not in {"group", "supergroup", "channel"}:
            return
        await self.enqueue(
            "/api/internal/tracked-chats",
            {
                "chat_id": chat_id,
                "chat_type": chat_type,
                "title": str(data.get("title") or chat_id)[:160],
                "username": data.get("username"),
                "bot_status": str(data.get("bot_status") or "unknown")[:24],
                "bot_is_present": bool(data.get("bot_is_present")),
                "bot_is_admin": bool(data.get("bot_is_admin")),
                "member_count": data.get("member_count"),
                "permissions": data.get("permissions") or {},
                "last_observed_at": str(data.get("last_observed_at") or ""),
                "last_actor_telegram_user_id": (
                    str(data["last_actor_telegram_user_id"])
                    if data.get("last_actor_telegram_user_id") else None
                ),
            },
            event_id=f"tracked-chat:{chat_id}:{rec.version}",
        )

    async def enqueue_results(self, giveaway_id: str, participants, winner_ids: set[str]) -> None:
        """Project final outcomes for approved entries after a winner decision."""
        for participant in participants:
            if participant.status != "approved" or participant.data.get("disqualified"):
                continue
            telegram_id = str(participant.data.get("telegram_id") or "")
            if not telegram_id.isdigit():
                continue
            outcome = "won" if str(participant.id) in winner_ids else "not_won"
            await self.enqueue(
                f"/api/internal/giveaways/{giveaway_id}/participants",
                {
                    "telegram_user_id": telegram_id,
                    "display_name": str(participant.data.get("name") or "Approved participant")[:100],
                    "username": participant.data.get("username"),
                    "profile_photo_url": None,
                    "outcome": outcome,
                    "eligible_voter_count": None,
                    "name_moderation_status": "approved",
                },
                event_id=f"result:{giveaway_id}:{participant.id}:{outcome}",
            )

    async def enqueue_participant_state(self, giveaway_id: str, rec) -> None:
        """Re-project an approved participant after a host eligibility change."""
        from types import SimpleNamespace
        telegram_id = rec.data.get("telegram_id")
        if not str(telegram_id or "").isdigit():
            return
        user = SimpleNamespace(id=int(telegram_id), username=rec.data.get("username"))
        status = "approved" if rec.status == "approved" else "pending_review"
        await self.enqueue_participant(giveaway_id, rec, user, status)

    async def enqueue_participant_snapshot(self, giveaway_id: str, participant) -> None:
        """Project the authoritative participant vote total after any count change.

        Versioning prevents an older outbox event from overwriting a newer
        Bot total (e.g. a delayed normal vote arriving after a membership
        deduction or a host's manual adjustment).
        """
        data = participant.data
        telegram_id = str(data.get("telegram_id") or "")
        if not telegram_id.isdigit():
            return
        version = max(1, int(getattr(participant, "version", 1) or 1))
        total = max(0, int(data.get("votes", 0) or 0))
        event_id = f"participant-votes:{giveaway_id}:{participant.id}:{version}"
        await self.enqueue(
            f"/api/internal/giveaways/{giveaway_id}/participant-votes",
            {
                "telegram_user_id": telegram_id,
                "votes_received": total,
                "votes_version": version,
                "event_id": event_id,
            },
            event_id=event_id,
        )

    async def enqueue_vote_details(
        self,
        giveaway_id: str,
        participant,
        user,
        vote_id: str | None = None,
        vote_version: int | None = None,
    ) -> None:
        # Each version of the same normal vote needs a distinct outbox event.
        # The stable vote ID stays in the suffix so Creator can update its row,
        # while the monotonically increasing version rejects delayed old switches.
        event_id = (
            f"{vote_id}:v{max(1, int(vote_version))}"
            if vote_id and vote_version is not None
            else vote_id or uuid.uuid4().hex
        )
        await self.enqueue(
            f"/api/internal/giveaways/{giveaway_id}/votes",
            {
                "event_id": event_id,
                "vote_version": max(1, int(vote_version or 1)),
                "candidate_telegram_user_id": str(participant.data.get("telegram_id")),
                "is_anonymous": False,
                "voter_telegram_user_id": str(user.id),
                "voter_display_name": str(getattr(user, "full_name", "") or "")[:100],
                "voter_username": getattr(user, "username", None),
                "voter_profile_photo_url": None,
            },
            event_id=event_id,
        )

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.flush_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Creator outbox worker error")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass

    async def flush_once(self, limit: int = 20) -> int:
        if not self.enabled or not self._client:
            return 0
        def read_rows():
            db = self._connect()
            try:
                rows = db.execute(
                    "SELECT * FROM creator_outbox WHERE sent_at IS NULL AND discarded_at IS NULL AND next_attempt_at<=? ORDER BY id LIMIT ?",
                    (time.time(), limit),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                db.close()
        rows = await asyncio.to_thread(read_rows)
        sent = 0
        for row in rows:
            try:
                response = await self._client.post(
                    self.api_url + row["path"],
                    json=json.loads(row["payload"]),
                    headers={"X-ZEVIX-INGEST-KEY": self.ingest_key},
                )
                if response.status_code in {400, 422}:
                    # A deterministic validation/business rejection cannot
                    # recover through retries (for example, a legacy self-vote
                    # event after the campaign policy has changed). Keep the
                    # event and its reason for diagnosis, but remove it from
                    # the hot retry queue so it cannot waste worker capacity.
                    def mark_discarded():
                        db = self._connect()
                        try:
                            db.execute(
                                "UPDATE creator_outbox SET attempts=attempts+1,discarded_at=?,last_error=? WHERE id=?",
                                (time.time(), f"Creator API HTTP {response.status_code} (permanent rejection)", row["id"]),
                            )
                            db.commit()
                        finally:
                            db.close()
                    await asyncio.to_thread(mark_discarded)
                    logger.warning(
                        "Creator sync event %s permanently rejected (HTTP %s); removed from retry queue",
                        row["event_id"], response.status_code,
                    )
                    continue
                if response.status_code >= 400:
                    raise RuntimeError(f"Creator API HTTP {response.status_code}")
                def mark_sent():
                    db = self._connect()
                    try:
                        db.execute("UPDATE creator_outbox SET sent_at=?,last_error=NULL WHERE id=?", (time.time(), row["id"]))
                        db.commit()
                    finally:
                        db.close()
                await asyncio.to_thread(mark_sent)
                sent += 1
            except Exception as exc:
                attempts = int(row["attempts"]) + 1
                delay = min(300, 2 ** min(attempts, 8))
                def mark_retry():
                    db = self._connect()
                    try:
                        db.execute(
                            "UPDATE creator_outbox SET attempts=?,next_attempt_at=?,last_error=? WHERE id=?",
                            (attempts, time.time() + delay, str(exc)[:250], row["id"]),
                        )
                        db.commit()
                    finally:
                        db.close()
                await asyncio.to_thread(mark_retry)
                logger.warning("Creator sync event %s queued for retry", row["event_id"])
        return sent
