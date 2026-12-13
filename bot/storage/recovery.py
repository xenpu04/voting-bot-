"""Crash-recovery entrypoint with encrypted backup fallback."""
from __future__ import annotations
import logging
logger=logging.getLogger("storage.recovery")
async def safe_boot(storage,owner_notifier=None,backup_service=None):
    try:
        result=await storage.rebuild_indexes()
        if result.get("loaded",0)==0 and backup_service is not None and backup_service.enabled:
            restored=backup_service.restore_latest_backup()
            if restored:
                result=await storage.rebuild_indexes()
                result["backup_restored"]=True
                result["backup_records"]=restored.get("records",0)
        if result.get("corrupt",0) and owner_notifier:
            await owner_notifier(f"⚠️ {result['corrupt']} corrupt storage record(s) were skipped.")
        return result
    except Exception as exc:
        logger.exception("Storage startup recovery failed")
        if owner_notifier: await owner_notifier("🚨 Storage failed to load. Do not create giveaways until the Owner checks recovery.")
        return {"loaded":0,"corrupt":0,"fatal":type(exc).__name__}
