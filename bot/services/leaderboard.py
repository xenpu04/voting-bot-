"""Public top ranking and Premium detailed stats."""
from __future__ import annotations
from utils.formatting import esc,leaderboard_header
MEDALS=("🥇","🥈","🥉")
class LeaderboardService:
    def __init__(self,records): self.records=records
    async def top(self,giveaway_id,limit=10):
        rows=await self.records.find("PARTICIPANT",giveaway_id=giveaway_id)
        rows=[x for x in rows if x.status=="approved" and not x.data.get("disqualified")]
        return sorted(rows,key=lambda x:x.data.get("votes",0),reverse=True)[:max(1,min(limit,50))]
    def format_free(self,rows):
        out=[leaderboard_header(False),""]
        for i,p in enumerate(rows): out.append(f"{MEDALS[i] if i<3 else str(i+1)+'.'} <b>{esc(p.data.get('name'))}</b> · {p.data.get('votes',0)}")
        return "\n".join(out) if rows else "🏆 <b>LEADERBOARD</b>\n\nNo approved entries yet."
    async def premium_stats(self,giveaway_id):
        return [{"participant_id":p.id,"name":p.data.get("name"),"votes":p.data.get("votes",0)} for p in await self.top(giveaway_id,50)]
