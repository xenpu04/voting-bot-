"""Premium plans, accounts, grants, expiry and warnings."""
from __future__ import annotations
import time
DAY=86400
class PremiumService:
    def __init__(self,records,audit): self.records=records; self.audit=audit
    async def create_plan(self,actor_id,plan_id,name,duration_days,price_inr,description="",features=None):
        if duration_days<=0 or price_inr<0: raise ValueError("Invalid plan duration/price")
        rec=await self.records.save("PREMIUM_PLAN",{"plan_id":plan_id,"name":name,"duration_days":duration_days,"price_inr":price_inr,"description":description,"features":features or [],"active":True})
        await self.audit.log("premium_plan_created",actor_id,details={"plan_id":plan_id}); return rec
    async def get_plan(self,plan_id): return await self.records.find_one("PREMIUM_PLAN",plan_id=plan_id)
    async def list_active_plans(self): return [p for p in await self.records.list("PREMIUM_PLAN") if p.data.get("active")]
    async def list_all_plans(self): return await self.records.list("PREMIUM_PLAN")
    async def remove_plan(self,actor_id,plan_id):
        rec=await self.get_plan(plan_id)
        if not rec:return None
        updated=await self.records.update(rec.id,data={"active":False})
        await self.audit.log("premium_plan_removed",actor_id,details={"plan_id":plan_id}); return updated
    async def get_account(self,user_id): return await self.records.find_one("PREMIUM_ACCOUNT",user_id=int(user_id))
    async def is_active(self,user_id):
        rec=await self.get_account(user_id); return bool(rec and float(rec.data.get("expires_at",0))>time.time())
    async def activate_or_extend(self,user_id,actor_id,duration_days,source,plan_id=None):
        if not 1<=int(duration_days)<=3650: raise ValueError("Premium duration must be 1–3650 days")
        now=time.time(); account=await self.get_account(user_id)
        previous=account.data.get("expires_at") if account else None
        base=previous if previous and previous>now else now; expires=base+int(duration_days)*DAY
        data={"user_id":int(user_id),"started_at":account.data.get("started_at",now) if account else now,
              "expires_at":expires,"plan_id":plan_id,"warned_thresholds":[]}
        if account: rec=await self.records.update(account.id,data=data,status="active")
        else: rec,_=await self.records.save_if_unique("PREMIUM_ACCOUNT",{"user_id":int(user_id)},data,status="active")
        await self.audit.log("premium_renewed" if previous and previous>now else "premium_activated",actor_id,details={"user_id":int(user_id),"source":source,"expires_at":expires})
        return rec,previous,expires
    async def revoke(self,user_id,actor_id,reason=""):
        rec=await self.get_account(user_id)
        if not rec:return None
        updated=await self.records.update(rec.id,data={"expires_at":time.time()},status="expired")
        await self.audit.log("premium_revoked",actor_id,details={"user_id":int(user_id),"reason":reason}); return updated
    async def check_and_expire_all(self):
        now=time.time(); expired=[]
        for rec in await self.records.list("PREMIUM_ACCOUNT"):
            if rec.data.get("expires_at",0)<=now and rec.status!="expired":
                updated=await self.records.update(rec.id,status="expired")
                if updated:expired.append(updated)
        return expired
    async def accounts_needing_expiry_warning(self,thresholds_days=(7,3,1)):
        now=time.time(); due=[]
        for rec in await self.records.list("PREMIUM_ACCOUNT",status="active"):
            left=(rec.data.get("expires_at",0)-now)/DAY
            crossed=sorted(t for t in thresholds_days if left<=t and t not in rec.data.get("warned_thresholds",[]))
            if crossed: due.append((rec,crossed[0],crossed))
        return due
    async def mark_warned(self,record_id,thresholds):
        rec=await self.records.get(record_id)
        if rec:
            values=[thresholds] if isinstance(thresholds,int) else list(thresholds)
            await self.records.update(record_id,data={"warned_thresholds":list(set(rec.data.get("warned_thresholds",[]))|set(values))})
