"""
services/voter_lookup_service.py

Owner-only "search by Telegram User ID" lookup for the /admin panel.
Given a Telegram user id, finds every VOTE this person has ever cast,
across every giveaway, and groups it into one user-centric profile:

    USER ID -> USER PROFILE -> SUMMARY -> THAT USER'S VOTING HISTORY

Deliberately separate from ExportService.voting_details():
  - ExportService.voting_details() is per-giveaway (needs a giveaway_id),
    Premium+host gated, and its audit trail also includes host
    MANUAL_VOTE add/remove actions (spec 67).
  - This service is global across every giveaway, owner-only, and only
    about votes a voter themselves cast — a host add/remove isn't
    something the voter did, so it's excluded here.

Both read from the same underlying VOTE records; nothing is duplicated
into a new table.
"""
from __future__ import annotations
from storage.record_manager import RecordManager


class VoterLookupService:
    def __init__(self, records: RecordManager):
        self.records = records

    async def lookup(self, user_id: int) -> dict | None:
        """Returns None if this user id has never cast a vote anywhere.
        Otherwise a profile dict with a 'history' list (newest vote
        first). Never raises on missing/partial data — a deleted
        giveaway or participant just falls back to '—' rather than
        crashing the lookup.
        """
        votes = await self.records.find("VOTE", voter_id=user_id)
        if not votes:
            return None

        history: list[dict] = []
        for v in votes:
            participant = await self.records.get(v.data.get("participant_id"))
            candidate_name = (participant.data.get("name") if participant else None) or "—"
            history.append({
                "at": v.created_at,
                "giveaway_id": v.data.get("giveaway_id"),
                "candidate_name": candidate_name,
                "status": v.status,
            })
        # Newest first — a lookup is almost always "what has this person
        # been doing lately", not a chronological replay.
        history.sort(key=lambda r: r["at"] or 0, reverse=True)

        # The most recently cast vote carries the freshest snapshot of
        # this voter's name/username (names/usernames can change; we
        # never guess or merge across records, just prefer the latest).
        latest = max(votes, key=lambda v: v.created_at or 0)
        display_name = (latest.data.get("voter_name") or "").strip() or None
        username = (latest.data.get("voter_username") or "").strip() or None

        giveaway_ids = {v.data.get("giveaway_id") for v in votes}
        timestamps = [v.created_at for v in votes if v.created_at]

        return {
            "user_id": user_id,
            "display_name": display_name,
            "username": username,
            "total_votes": len(votes),
            "unique_giveaways": len(giveaway_ids),
            "first_vote_at": min(timestamps) if timestamps else None,
            "last_vote_at": max(timestamps) if timestamps else None,
            "history": history,
        }
