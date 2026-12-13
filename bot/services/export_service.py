"""CSV/XLSX/JSON campaign results and detailed host voting history."""
from __future__ import annotations
import csv,io,json
from openpyxl import Workbook
from utils.formatting import fmt_time_exact
class ExportService:
    def __init__(self,records):self.records=records
    async def _ranked(self,giveaway_id,winner_ids):
        rows=await self.records.find("PARTICIPANT",giveaway_id=giveaway_id)
        rows=[p for p in rows if p.status=="approved" and not p.data.get("disqualified")]
        rows.sort(key=lambda p:p.data.get("votes",0),reverse=True)
        return [{"rank":i,"name":p.data.get("name"),"telegram_id":p.data.get("telegram_id"),
                 "votes":p.data.get("votes",0),"winner":p.id in winner_ids} for i,p in enumerate(rows,1)]
    async def export_csv(self,giveaway_id,winner_ids):
        buf=io.StringIO(); rows=await self._ranked(giveaway_id,winner_ids)
        w=csv.DictWriter(buf,fieldnames=["rank","name","telegram_id","votes","winner"]);w.writeheader();w.writerows(rows)
        return buf.getvalue().encode("utf-8-sig")
    async def export_xlsx(self,giveaway_id,winner_ids):
        wb=Workbook();ws=wb.active;ws.title="Results";ws.append(["Rank","Name","Telegram ID","Votes","Winner"])
        for row in await self._ranked(giveaway_id,winner_ids):ws.append([row["rank"],row["name"],row["telegram_id"],row["votes"],"Yes" if row["winner"] else ""])
        out=io.BytesIO();wb.save(out);return out.getvalue()
    async def export_json(self,giveaway_id,winner_ids):
        return json.dumps(await self._ranked(giveaway_id,winner_ids),ensure_ascii=False,indent=2).encode()
    async def voting_details(self,giveaway_id):
        people={p.id:p for p in await self.records.find("PARTICIPANT",giveaway_id=giveaway_id)}
        rows=[]
        for vote in await self.records.find("VOTE",giveaway_id=giveaway_id):
            p=people.get(vote.data.get("participant_id"))
            rows.append({"at":vote.created_at,"kind":"VOTE","voter_id":vote.data.get("voter_id"),
                "voter_name":vote.data.get("voter_name",""),"voter_username":vote.data.get("voter_username",""),
                "participant_id":vote.data.get("participant_id"),"voted_for":p.data.get("name","Unknown") if p else "Unknown",
                "voted_for_telegram_id":p.data.get("telegram_id") if p else None,"amount":1,
                "status":vote.status,"restored":bool(vote.data.get("restored")),"deduction_reason":vote.data.get("deduction_reason","")})
        return sorted(rows,key=lambda x:x["at"])
    async def voting_details_csv(self,giveaway_id):
        rows=await self.voting_details(giveaway_id);out=io.StringIO();writer=csv.writer(out)
        fields=["#","Exact Time","Voter ID","Voter Name","Username","Voted For","Voted For Telegram ID","Status","Restored","Deduction Reason"]
        writer.writerow(fields)
        for i,r in enumerate(rows,1):writer.writerow([i,fmt_time_exact(r["at"]),r["voter_id"],r["voter_name"],r["voter_username"],r["voted_for"],r["voted_for_telegram_id"],r["status"],r["restored"],r["deduction_reason"]])
        return out.getvalue().encode("utf-8-sig")
    async def voting_details_xlsx(self,giveaway_id):
        rows=await self.voting_details(giveaway_id);wb=Workbook();ws=wb.active;ws.title="Voting Details"
        ws.append(["#","Exact Time","Voter ID","Voter Name","Username","Voted For","Voted For Telegram ID","Status","Restored","Deduction Reason"])
        for i,r in enumerate(rows,1):ws.append([i,fmt_time_exact(r["at"]),r["voter_id"],r["voter_name"],r["voter_username"],r["voted_for"],r["voted_for_telegram_id"],r["status"],r["restored"],r["deduction_reason"]])
        out=io.BytesIO();wb.save(out);return out.getvalue()
