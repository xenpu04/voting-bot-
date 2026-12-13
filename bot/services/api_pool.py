"""Reliability-oriented API key failover; respects provider quotas."""
from __future__ import annotations
import logging, random, time
from dataclasses import dataclass
logger=logging.getLogger("api_pool")
@dataclass
class KeyStatus:
    key:str
    healthy:bool=True
    cooldown_until:float=0.0
    last_success:float|None=None
    last_error:str|None=None
    def label(self): return f"key_ending_{self.key[-4:]}" if len(self.key)>=4 else "key_***"
def is_valid_groq_key_format(key:str)->bool: return key.startswith("gsk_")
def is_valid_gemini_key_format(key:str)->bool: return key.startswith("AIza")
class ApiKeyPool:
    def __init__(self,keys,provider_name="Groq",format_check=is_valid_groq_key_format,format_hint="'gsk_...'"):
        self._statuses=[KeyStatus(k) for k in keys if k]
        for item in self._statuses:
            if not format_check(item.key): item.healthy=False; item.last_error="invalid key format"
    def has_keys(self): return bool(self._statuses)
    def get_available_key(self,exclude=None):
        now=time.time(); available=[x for x in self._statuses if x.healthy and x.cooldown_until<=now and x is not exclude]
        return random.choice(available) if available else None
    def report_success(self,status):
        status.healthy=True; status.cooldown_until=0; status.last_success=time.time(); status.last_error=None
    def report_failure(self,status,error,cooldown_seconds=60):
        status.last_error=str(error)[:300]; status.cooldown_until=time.time()+max(1,cooldown_seconds)
        if any(x in str(error).upper() for x in ("401","403","INVALID_API_KEY","UNAUTHENTICATED")): status.healthy=False
    def health_report(self):
        now=time.time()
        return {"configured_keys":len(self._statuses),"healthy":sum(x.healthy and x.cooldown_until<=now for x in self._statuses),
                "cooldown":sum(x.cooldown_until>now for x in self._statuses),"unhealthy":sum(not x.healthy for x in self._statuses),
                "wrong_format":sum(x.last_error=="invalid key format" for x in self._statuses),
                "keys":[{"label":x.label(),"last_error":x.last_error,"cooldown_remaining":max(0,int(x.cooldown_until-now))} for x in self._statuses]}
