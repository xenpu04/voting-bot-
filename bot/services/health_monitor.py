"""Linux/container health metrics and rate-limited Owner warnings."""
from __future__ import annotations
import os,shutil,time
from pathlib import Path
def _memory():
    try:
        values={}
        for line in Path("/proc/meminfo").read_text().splitlines():
            k,v=line.split(":",1)
            if k in {"MemTotal","MemAvailable"}: values[k]=int(v.strip().split()[0])
        return round(100*(1-values["MemAvailable"]/values["MemTotal"]),1)
    except Exception:return None
def collect_metrics(path="."):
    disk=shutil.disk_usage(path)
    try: load=os.getloadavg()[0]
    except (AttributeError,OSError): load=None
    cpu=os.cpu_count() or 1
    return {"memory_percent":_memory(),"disk_percent":round(disk.used/disk.total*100,1) if disk.total else 0,
            "disk_free_bytes":disk.free,"load_per_core":round(load/cpu,2) if load is not None else None,"cpu_count":cpu}
class HealthMonitorService:
    def __init__(self,bot,owner_id,memory_threshold=90,disk_threshold=90,load_per_core_threshold=1.5,alert_cooldown_seconds=1800):
        self.bot=bot;self.owner_id=owner_id;self.memory_threshold=memory_threshold;self.disk_threshold=disk_threshold;self.load_threshold=load_per_core_threshold;self.cooldown=alert_cooldown_seconds;self.last={}
    def snapshot(self):
        m=collect_metrics(); alerts=[]
        if m["memory_percent"] is not None and m["memory_percent"]>=self.memory_threshold:alerts.append("memory")
        if m["disk_percent"]>=self.disk_threshold:alerts.append("disk")
        if m["load_per_core"] is not None and m["load_per_core"]>=self.load_threshold:alerts.append("load")
        m["alerts"]=alerts; return m
    async def check_and_alert(self):
        m=self.snapshot(); now=time.time()
        for key in m["alerts"]:
            if now-self.last.get(key,0)<self.cooldown: continue
            self.last[key]=now
            try: await self.bot.send_message(self.owner_id,f"⚠️ VPS {key} threshold exceeded. Check /admin health.")
            except Exception: pass
        return m
