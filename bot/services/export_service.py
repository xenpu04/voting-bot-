"""
services/export_service.py
Premium export of giveaway results (spec 67). Detailed per-voter export
requires host authorization; the public export never leaks the full voter
list — only participant name/id/votes/rank/winner status.
"""
from __future__ import annotations
import csv
import io
import json
from openpyxl import Workbook
from storage.record_manager import RecordManager


class ExportService:
    def __init__(self, records: RecordManager):
        self.records = records

    async def _ranked_results(self, giveaway_id: str, winners_ids: set[str]):
        participants = await self.records.find("PARTICIPANT", giveaway_id=giveaway_id)
        approved = [p for p in participants if p.status == "approved"]
        approved.sort(key=lambda p: p.data.get("votes", 0), reverse=True)
        rows = []
        for i, p in enumerate(approved, start=1):
            rows.append({
                "rank": i,
                "name": p.data.get("name"),
                "telegram_id": p.data.get("telegram_id"),
                "votes": p.data.get("votes", 0),
                "winner": p.id in winners_ids,
            })
        return rows

    async def export_csv(self, giveaway_id: str, winners_ids: set[str]) -> bytes:
        rows = await self._ranked_results(giveaway_id, winners_ids)
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=["rank", "name", "telegram_id", "votes", "winner"])
        writer.writeheader()
        writer.writerows(rows)
        return buf.getvalue().encode("utf-8")

    async def export_xlsx(self, giveaway_id: str, winners_ids: set[str]) -> bytes:
        rows = await self._ranked_results(giveaway_id, winners_ids)
        wb = Workbook()
        ws = wb.active
        ws.title = "Results"
        ws.append(["Rank", "Name", "Telegram ID", "Votes", "Winner"])
        for r in rows:
            ws.append([r["rank"], r["name"], r["telegram_id"], r["votes"], "Yes" if r["winner"] else ""])
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    async def export_json(self, giveaway_id: str, winners_ids: set[str]) -> bytes:
        rows = await self._ranked_results(giveaway_id, winners_ids)
        return json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8")

    async def export_detailed_vote_history(self, giveaway_id: str) -> bytes:
        """Host-authorized only — caller must check permissions before calling this."""
        votes = await self.records.find("VOTE", giveaway_id=giveaway_id)
        rows = [
            {
                "voter_id": v.data.get("voter_id"),
                "participant_id": v.data.get("participant_id"),
                "status": v.status,
                "created_at": v.created_at,
                "restored": v.data.get("restored", False),
            }
            for v in votes
        ]
        return json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8")

    async def voting_details(self, giveaway_id: str) -> list[dict]:
        """Return chronological normal-vote and host-adjustment audit rows.

        This is a host-only export; callers must authorize the host before
        exposing voter identities.
        """
        participants = await self.records.find("PARTICIPANT", giveaway_id=giveaway_id)
        by_id = {p.id: p for p in participants}
        rows: list[dict] = []

        for vote in await self.records.find("VOTE", giveaway_id=giveaway_id):
            participant_id = vote.data.get("participant_id", "")
            participant = by_id.get(participant_id)
            rows.append({
                "at": vote.created_at,
                "kind": "VOTE",
                "voter_id": vote.data.get("voter_id"),
                "voter_name": vote.data.get("voter_name", ""),
                "voter_username": vote.data.get("voter_username", ""),
                "participant_id": participant_id,
                "voted_for": participant.data.get("name", "Unknown participant") if participant else "Unknown participant",
                "voted_for_telegram_id": participant.data.get("telegram_id") if participant else None,
                "amount": 1,
                "status": vote.status,
                "restored": bool(vote.data.get("restored", False)),
                "deduction_reason": vote.data.get("deduction_reason", ""),
            })

        for action in await self.records.find("MANUAL_VOTE", giveaway_id=giveaway_id):
            participant_id = action.data.get("participant_id", "")
            participant = by_id.get(participant_id)
            direction = str(action.data.get("direction", "ADD")).upper()
            raw_amount = abs(int(action.data.get("amount", 0) or 0))
            is_remove = direction in {"REMOVE", "SUBTRACT"}
            rows.append({
                "at": action.created_at,
                "kind": "HOST_REMOVE" if is_remove else "HOST_ADD",
                "voter_id": action.data.get("host_id"),
                "voter_name": "Host",
                "voter_username": "",
                "participant_id": participant_id,
                "voted_for": participant.data.get("name", "Unknown participant") if participant else "Unknown participant",
                "voted_for_telegram_id": participant.data.get("telegram_id") if participant else None,
                "amount": -raw_amount if is_remove else raw_amount,
                "status": "undone" if action.data.get("undone") else action.status,
                "restored": False,
                "deduction_reason": "",
            })

        rows.sort(key=lambda row: row.get("at") or 0)
        return rows

    async def voting_details_csv(self, giveaway_id: str) -> bytes:
        from utils.formatting import fmt_time_exact

        rows = await self.voting_details(giveaway_id)
        fields = [
            "#", "Exact Time", "Kind", "Voter ID", "Voter Name",
            "Voter Username", "Voted For", "Voted For Telegram ID",
            "Amount", "Status", "Restored", "Deduction Reason",
        ]
        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(fields)
        for index, row in enumerate(rows, start=1):
            writer.writerow([
                index, fmt_time_exact(row.get("at")), row.get("kind", ""),
                row.get("voter_id", ""), row.get("voter_name", ""),
                row.get("voter_username", ""), row.get("voted_for", ""),
                row.get("voted_for_telegram_id", ""), row.get("amount", 0),
                row.get("status", ""), "yes" if row.get("restored") else "no",
                row.get("deduction_reason", ""),
            ])
        return buf.getvalue().encode("utf-8-sig")

    async def voting_details_xlsx(self, giveaway_id: str) -> bytes:
        from utils.formatting import fmt_time_exact

        rows = await self.voting_details(giveaway_id)
        wb = Workbook()
        ws = wb.active
        ws.title = "Voting Details"
        ws.append([
            "#", "Exact Time", "Kind", "Voter ID", "Voter Name",
            "Voter Username", "Voted For", "Voted For Telegram ID",
            "Amount", "Status", "Restored", "Deduction Reason",
        ])
        for index, row in enumerate(rows, start=1):
            ws.append([
                index, fmt_time_exact(row.get("at")), row.get("kind", ""),
                row.get("voter_id", ""), row.get("voter_name", ""),
                row.get("voter_username", ""), row.get("voted_for", ""),
                row.get("voted_for_telegram_id", ""), row.get("amount", 0),
                row.get("status", ""), "Yes" if row.get("restored") else "No",
                row.get("deduction_reason", ""),
            ])
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
