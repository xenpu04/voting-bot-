"""Manual payment requests; activation is reserved for authorized verification."""
from __future__ import annotations
class PaymentError(Exception): pass
class PaymentService:
    def __init__(self,records,audit,premium): self.records=records; self.audit=audit; self.premium=premium
    async def submit_payment(self,user_id,plan_record_id,reference,proof_file_id=None):
        plan=await self.records.get(plan_record_id)
        if not plan or not plan.data.get("active"): raise PaymentError("invalid_plan")
        rec=await self.records.save("PREMIUM_PAYMENT",{"user_id":int(user_id),"plan_record_id":plan_record_id,
          "plan_id":plan.data.get("plan_id"),"amount_inr":plan.data.get("price_inr"),"duration_days":plan.data.get("duration_days"),
          "reference":reference,"proof_file_id":proof_file_id},status="pending")
        await self.audit.log("payment_submitted",user_id,details={"payment_id":rec.id}); return rec
    async def list_pending(self): return await self.records.list("PREMIUM_PAYMENT",status="pending")
    async def user_history(self,user_id): return await self.records.find("PREMIUM_PAYMENT",user_id=int(user_id))
    async def approve(self,payment_id,verifier_id):
        payment=await self.records.get(payment_id)
        if not payment: raise PaymentError("not_found")
        claimed=await self.records.try_transition(payment_id,"pending","approved")
        if not claimed: raise PaymentError("not_pending")
        ref=payment.data.get("reference")
        duplicates=[p for p in await self.records.find("PREMIUM_PAYMENT",reference=ref) if p.status=="approved" and p.id!=payment_id]
        if duplicates:
            await self.records.update(payment_id,status="rejected",data={"reject_reason":"Duplicate payment reference"})
            await self.audit.log("payment_duplicate_reference_blocked",verifier_id,details={"payment_id":payment_id})
            raise PaymentError("duplicate_reference")
        acc,prev,new=await self.premium.activate_or_extend(payment.data["user_id"],verifier_id,payment.data["duration_days"],"payment",payment.data.get("plan_id"))
        await self.records.save("PREMIUM_TRANSACTION",{"user_id":payment.data["user_id"],"payment_id":payment_id,"plan_id":payment.data.get("plan_id"),"amount_inr":payment.data.get("amount_inr"),"verified_by":verifier_id,"previous_expiry":prev,"new_expiry":new},status="completed")
        await self.audit.log("payment_approved",verifier_id,details={"payment_id":payment_id})
        return acc,prev,new
    async def reject(self,payment_id,verifier_id,reason):
        payment=await self.records.get(payment_id)
        if not payment: raise PaymentError("not_found")
        claimed=await self.records.try_transition(payment_id,"pending","rejected",data={"reject_reason":reason})
        if not claimed: raise PaymentError("not_pending")
        await self.audit.log("payment_rejected",verifier_id,details={"payment_id":payment_id,"reason":reason}); return claimed
