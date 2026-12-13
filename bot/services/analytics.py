"""
services/analytics.py
Aggregates counts for host/owner dashboards (spec 65).
"""
from __future__ import annotations
from typing import TYPE_CHECKING
import time

if TYPE_CHECKING:
    from storage.record_manager import RecordManager


class AnalyticsService:
    def __init__(self, records: RecordManager):
        self.records = records

    async def giveaway_stats(self, giveaway_id: str) -> dict:
        participants = await self.records.find("PARTICIPANT", giveaway_id=giveaway_id)
        votes = await self.records.find("VOTE", giveaway_id=giveaway_id)
        manual = await self.records.find("MANUAL_VOTE", giveaway_id=giveaway_id)
        deductions = [v for v in votes if v.status == "deducted"]
        restored = [v for v in votes if v.data.get("restored")]
        pending = [p for p in participants if p.status == "pending_review"]

        return {
            "participants": len(participants),
            "approved": len([p for p in participants if p.status == "approved"]),
            "rejected": len([p for p in participants if p.status == "rejected"]),
            "pending_review": len(pending),
            "valid_votes": len([v for v in votes if v.status == "valid"]),
            "deducted_votes": len(deductions),
            "restored_votes": len(restored),
            "manual_votes": len(manual),
        }

    async def owner_overview(self) -> dict:
        giveaways = await self.records.list("GIVEAWAY")
        payments = await self.records.list("PREMIUM_PAYMENT")
        premium_accounts = await self.records.list("PREMIUM_ACCOUNT")
        return {
            "total_giveaways": len(giveaways),
            "active_giveaways": len([g for g in giveaways if g.data.get("state") == "ACTIVE"]),
            "pending_payments": len([p for p in payments if p.status == "pending"]),
            "approved_payments": len([p for p in payments if p.status == "approved"]),
            "premium_accounts": len(premium_accounts),
        }

    async def global_analytics(self, days: int = 30) -> dict:
        """Cross-giveaway overview for the requested rolling time window."""
        days = max(1, min(int(days), 365))
        cutoff = time.time() - days * 86400
        giveaways = [g for g in await self.records.list("GIVEAWAY") if g.created_at >= cutoff]
        participants = [p for p in await self.records.list("PARTICIPANT") if p.created_at >= cutoff]
        votes = [v for v in await self.records.list("VOTE") if v.created_at >= cutoff]
        manual_votes = [v for v in await self.records.list("MANUAL_VOTE") if v.created_at >= cutoff]
        by_giveaway: dict[str, dict] = {}
        for g in giveaways:
            by_giveaway[g.id] = {
                "title": g.data.get("title", "Untitled"),
                "state": g.data.get("state", g.status),
                "participants": 0,
                "valid_votes": 0,
                "host_id": g.data.get("host_id"),
            }
        for p in participants:
            target = by_giveaway.get(p.data.get("giveaway_id"))
            if target is not None:
                target["participants"] += 1
        for v in votes:
            target = by_giveaway.get(v.data.get("giveaway_id"))
            if target is not None and v.status == "valid":
                target["valid_votes"] += 1
        ranked = sorted(by_giveaway.values(), key=lambda x: (x["valid_votes"], x["participants"]), reverse=True)
        return {
            "days": days,
            "giveaways": len(giveaways),
            "active_giveaways": sum(1 for g in giveaways if g.data.get("state") == "ACTIVE"),
            "ended_giveaways": sum(1 for g in giveaways if g.data.get("state") == "ENDED"),
            "participants": len(participants),
            "approved_participants": sum(1 for p in participants if p.status == "approved"),
            "pending_participants": sum(1 for p in participants if p.status == "pending_review"),
            "rejected_participants": sum(1 for p in participants if p.status == "rejected"),
            "valid_votes": sum(1 for v in votes if v.status == "valid"),
            "deducted_votes": sum(1 for v in votes if v.status == "deducted"),
            "manual_votes": len(manual_votes),
            "top_giveaways": ranked[:5],
        }
