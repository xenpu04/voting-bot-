"""
services/leaderboard.py
Free (top ranking) vs Premium (historical, growth, filtering) leaderboards.
All standings use one reconciled vote total: valid voter records plus active
host adjustments, with the participant counter retained for legacy campaigns.
"""
from __future__ import annotations

import copy
from storage.record_manager import RecordManager
from utils.formatting import leaderboard_header, esc
from utils.premium_style import badge

MEDALS = ["🥇", "🥈", "🥉"]


def _safe_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


class LeaderboardService:
    def __init__(self, records: RecordManager):
        self.records = records

    async def _effective_vote_counts(self, giveaway_id: str, participants) -> dict[str, int]:
        """Reconcile counters against durable normal-vote and host-adjustment records.

        MANUAL_VOTE is a separate record type from VOTE. When host adjustments
        exist, reconstruct the net total from valid normal votes plus all
        non-undone host additions/removals. This also repairs counters where a
        manual record was saved but a competing read/modify/write lost its
        participant-counter increment. For legacy campaigns with no manual
        ledger, never reduce a previously stored counter.
        """
        participant_ids = {p.id for p in participants}
        if not participant_ids:
            return {}

        votes = await self.records.find("VOTE", giveaway_id=giveaway_id)
        manual = await self.records.find("MANUAL_VOTE", giveaway_id=giveaway_id)

        normal_counts: dict[str, int] = {}
        for vote in votes:
            pid = str(vote.data.get("participant_id") or "")
            if pid in participant_ids and vote.status == "valid":
                normal_counts[pid] = normal_counts.get(pid, 0) + 1

        manual_deltas: dict[str, int] = {}
        has_manual_ledger: set[str] = set()
        for action in manual:
            pid = str(action.data.get("participant_id") or "")
            if pid not in participant_ids:
                continue
            has_manual_ledger.add(pid)
            if action.status != "valid" or action.data.get("undone"):
                continue
            amount = abs(_safe_int(action.data.get("amount")))
            direction = str(action.data.get("direction") or "ADD").upper()
            delta = -amount if direction in {"REMOVE", "SUBTRACT"} else amount
            manual_deltas[pid] = manual_deltas.get(pid, 0) + delta

        counts: dict[str, int] = {}
        for participant in participants:
            pid = participant.id
            stored = max(0, _safe_int(participant.data.get("votes")))
            ledger = max(0, normal_counts.get(pid, 0) + manual_deltas.get(pid, 0))
            # If any host ledger entries exist, that ledger is authoritative:
            # it accounts for add, remove and undo operations. With no manual
            # history, preserve higher legacy counters while recovering any
            # missing normal-vote increments from durable VOTE records.
            counts[pid] = ledger if pid in has_manual_ledger else max(stored, ledger)
        return counts

    async def ranked_all(self, giveaway_id: str):
        participants = await self.records.find("PARTICIPANT", giveaway_id=giveaway_id)
        approved = [
            p for p in participants
            if p.status == "approved" and not p.data.get("disqualified")
        ]
        counts = await self._effective_vote_counts(giveaway_id, approved)
        ranked = []
        for participant in approved:
            item = copy.copy(participant)
            item.data = {**participant.data, "votes": counts.get(participant.id, 0)}
            ranked.append(item)
        return sorted(ranked, key=lambda p: _safe_int(p.data.get("votes")), reverse=True)

    async def top(self, giveaway_id: str, limit: int = 10):
        ranked = await self.ranked_all(giveaway_id)
        return ranked[:max(0, int(limit))]

    async def vote_count(self, giveaway_id: str, participant_id: str) -> int:
        participant = await self.records.get(participant_id)
        if participant is None or participant.type != "PARTICIPANT":
            return 0
        counts = await self._effective_vote_counts(giveaway_id, [participant])
        return counts.get(participant_id, max(0, _safe_int(participant.data.get("votes"))))

    def format_free(self, ranked) -> str:
        lines = [leaderboard_header(premium=False), ""]
        for i, p in enumerate(ranked):
            medal = MEDALS[i] if i < 3 else f"{i + 1}."
            lines.append(f"{medal} <b>{esc(p.data.get('name'))}</b>  ·  🗳 <b>{p.data.get('votes', 0)}</b>")
        return "\n".join(lines) if len(ranked) else leaderboard_header(premium=False) + "\n\nNo participants yet."

    async def live_text(self, giveaway_id: str, title: str = "Giveaway") -> str:
        ranked = await self.ranked_all(giveaway_id)
        if not ranked:
            return (
                "🏆 <b>LIVE TOP 3 LEADERBOARD</b>\n"
                f"<b>{esc(title)}</b>\n\n"
                "No approved contestants yet."
            )

        total_votes = sum(max(0, _safe_int(p.data.get("votes"))) for p in ranked)
        lines = [
            "🏆 <b>LIVE TOP 3 LEADERBOARD</b>",
            f"<b>{esc(title)}</b>",
            "━━━━━━━━━━━━━━━━",
            "",
        ]
        for index, participant in enumerate(ranked[:3]):
            votes = max(0, _safe_int(participant.data.get("votes")))
            percent = (votes / total_votes * 100) if total_votes else 0.0
            medal = MEDALS[index]
            lines.append(
                f"{medal} <b>{esc(participant.data.get('name'))}</b>\n"
                f"   🗳 <b>{votes}</b> votes · <b>{percent:.1f}%</b>"
            )
        lines.extend([
            "",
            f"📊 Total votes: <b>{total_votes}</b>",
            "<i>Automatically updated after vote changes.</i>",
        ])
        return "\n".join(lines)

    async def premium_stats(self, giveaway_id: str):
        """Advanced ranking with vote-growth using vote timestamps."""
        votes = await self.records.find("VOTE", giveaway_id=giveaway_id)
        participants = {
            p.id: p for p in await self.records.find("PARTICIPANT", giveaway_id=giveaway_id)
            if not p.data.get("disqualified")
        }
        counts = await self._effective_vote_counts(giveaway_id, list(participants.values()))
        growth: dict[str, list[float]] = {}
        for vote in votes:
            if vote.status != "valid":
                continue
            growth.setdefault(vote.data.get("participant_id", ""), []).append(vote.created_at)
        stats = []
        for pid, participant in participants.items():
            timestamps = sorted(growth.get(pid, []))
            stats.append(
                {
                    "name": participant.data.get("name"),
                    "votes": counts.get(pid, max(0, _safe_int(participant.data.get("votes")))),
                    "first_vote_at": timestamps[0] if timestamps else None,
                    "last_vote_at": timestamps[-1] if timestamps else None,
                    "vote_timestamps": timestamps,
                }
            )
        return sorted(stats, key=lambda item: item["votes"], reverse=True)
