"""
services/cleanup_service.py
Data-retention sweep: an ended giveaway (and every record tied to it —
participants, votes, contestant-publish claims, audit entries) is deleted
GIVEAWAY_RETENTION_SECONDS after it ended, so the storage index/snapshot
doesn't grow forever from giveaways nobody needs anymore.

Only ENDED giveaways are ever touched — a still-ACTIVE giveaway (however
old) is never deleted, since it may still be collecting votes.

Deliberately does NOT touch CHANNEL, CONFIG or PREMIUM_* records — those
aren't tied to any single giveaway's lifecycle.
"""
from __future__ import annotations
import logging
import time
from storage.record_manager import RecordManager

logger = logging.getLogger("cleanup")

GIVEAWAY_RETENTION_SECONDS = 3 * 24 * 60 * 60  # 3 days after the giveaway ended

# Every record type that carries a giveaway_id and should be purged
# alongside the GIVEAWAY record itself once it's old enough.
# BUG FIX: "MANUAL_VOTE" (host +/- vote adjustments, services/vote_service.py
# add_manual_vote/remove_manual_vote) also carries a giveaway_id and was
# missing from this tuple — those records were never swept, so they sat
# in the index/snapshot forever after their giveaway (and every other
# related record) was already gone. This is the opposite of "deletes too
# much": it's an under-deletion leak, but it's still part of "everything
# tied to this giveaway" that the module docstring above promises to purge.
_RELATED_TYPES = ("PARTICIPANT", "VOTE", "MANUAL_VOTE", "CONTESTANT_PUBLISH", "AUDIT")


class CleanupService:
    def __init__(self, records: RecordManager):
        self.records = records

    async def sweep_expired_giveaways(self, now: float | None = None) -> dict:
        """Deletes every ENDED giveaway (+ its participants/votes/
        contestant-publish claims/audit entries) whose ended_at is older
        than GIVEAWAY_RETENTION_SECONDS.

        A giveaway that reached ENDED before this feature existed has no
        ended_at yet — rather than deleting those immediately (which
        could surprise a host who ended something last month, expecting
        it to still be reviewable), this backfills ended_at = now on
        first sight, so it gets the same 3-day grace period starting
        from today instead.

        Returns {"giveaways_deleted": int, "related_records_deleted": int}
        for the caller (the background job) to log.
        """
        now = now if now is not None else time.time()
        giveaways_deleted = 0
        related_deleted = 0

        ended = await self.records.list("GIVEAWAY", status="ENDED")
        for g in ended:
            ended_at = g.data.get("ended_at")
            if ended_at is None:
                await self.records.update(g.id, data={"ended_at": now})
                continue

            if now - ended_at < GIVEAWAY_RETENTION_SECONDS:
                continue

            for type_ in _RELATED_TYPES:
                related = await self.records.find(type_, giveaway_id=g.id)
                for r in related:
                    if await self.records.delete(r.id):
                        related_deleted += 1

            if await self.records.delete(g.id):
                giveaways_deleted += 1
                logger.info(
                    "Deleted ended giveaway %s (ended %ds ago) and its related records",
                    g.id, int(now - ended_at),
                )

        return {"giveaways_deleted": giveaways_deleted, "related_records_deleted": related_deleted}
