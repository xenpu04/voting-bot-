"""Owner-only voter profile/history lookup across all giveaways."""
from __future__ import annotations
from storage.record_manager import RecordManager


class VoterLookupService:
    def __init__(self, records: RecordManager):
        self.records = records

    async def lookup(self, telegram_id: int) -> dict | None:
        user_records = await self.records.find("USER", user_id=int(telegram_id))
        bot_users = await self.records.find("BOT_USER", user_id=int(telegram_id))
        votes = await self.records.find("VOTE", voter_id=int(telegram_id))
        if not user_records and not bot_users and not votes:
            return None
        profile_rec = user_records[-1] if user_records else (bot_users[-1] if bot_users else None)
        history = []
        for vote in votes:
            giveaway_id = vote.data.get("giveaway_id")
            participant_id = vote.data.get("participant_id")
            participant = await self.records.get(participant_id) if participant_id else None
            giveaway = await self.records.get(giveaway_id) if giveaway_id else None
            history.append({
                "created_at": vote.created_at,
                "giveaway_id": giveaway_id,
                "giveaway_title": giveaway.data.get("title", "Unknown") if giveaway else "Unknown",
                "participant_id": participant_id,
                "participant_name": participant.data.get("name", "Unknown") if participant else "Unknown",
                "status": vote.status,
                "restored": bool(vote.data.get("restored")),
            })
        return {
            "telegram_id": int(telegram_id),
            "username": profile_rec.data.get("username") if profile_rec else None,
            "name": profile_rec.data.get("name") if profile_rec else None,
            "history": sorted(history, key=lambda item: item["created_at"], reverse=True),
            "total_votes": len(votes),
            "valid_votes": sum(1 for vote in votes if vote.status == "valid"),
        }
