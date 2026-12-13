"""Per-account rate limits and callback replay protection."""
from __future__ import annotations
import time
from collections import defaultdict,deque
class Window:
    def __init__(self,limit:int,seconds:float): self.limit=limit; self.seconds=seconds; self.items=defaultdict(deque)
    def allow(self,key:str)->bool:
        now=time.monotonic(); bucket=self.items[key]
        while bucket and now-bucket[0]>self.seconds: bucket.popleft()
        if len(bucket)>=self.limit: return False
        bucket.append(now); return True
class AntiAbuseService:
    def __init__(self):
        self.vote=Window(5,10); self.registration=Window(3,60); self.ai=Window(20,60)
        self.payment=Window(5,300); self.export=Window(3,300); self.connect=Window(5,60)
        self.seen={}
    def allow_vote(self,uid): return self.vote.allow(str(uid))
    def allow_registration(self,uid): return self.registration.allow(str(uid))
    def allow_ai_call(self,scope="global"): return self.ai.allow(str(scope))
    def allow_payment_submission(self,uid): return self.payment.allow(str(uid))
    def allow_export(self,uid): return self.export.allow(str(uid))
    def allow_channel_connect(self,uid): return self.connect.allow(str(uid))
    def is_replay(self,callback_id):
        now=time.monotonic()
        self.seen={k:v for k,v in self.seen.items() if now-v<300}
        if callback_id in self.seen: return True
        self.seen[callback_id]=now; return False
