"""Ephemeral sliding-window and replay caches."""
from __future__ import annotations
import time
from collections import defaultdict,deque
class RateLimiter:
    def __init__(self,max_calls:int,per_seconds:float): self.limit=max_calls; self.window=per_seconds; self.hits=defaultdict(deque)
    def allow(self,key:str)->bool:
        now=time.monotonic(); q=self.hits[key]
        while q and now-q[0]>self.window: q.popleft()
        if len(q)>=self.limit: return False
        q.append(now); return True
class ReplayGuard:
    def __init__(self,ttl_seconds=300): self.ttl=ttl_seconds; self.seen={}
    def seen_before(self,key):
        now=time.monotonic()
        if len(self.seen)>5000: self.seen={k:v for k,v in self.seen.items() if now-v<self.ttl}
        if key in self.seen and now-self.seen[key]<self.ttl: return True
        self.seen[key]=now; return False
