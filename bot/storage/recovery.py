"""
storage/recovery.py
Corruption-tolerant helpers used at startup (spec section 88): if a record
in the local snapshot is malformed, skip it, log a sanitized warning, and
keep booting rather than crashing the whole bot.
"""
from __future__ import annotations
import logging

logger = logging.getLogger("storage.recovery")


async def safe_boot(storage, owner_notifier=None, backup_service=None) -> dict:
    """
    Wraps rebuild_indexes with a top-level guard. If indexing itself throws
    (e.g. disk unreadable), the bot still starts with an empty index rather
    than refusing to boot, and the owner is notified if a notifier callback
    is supplied.
    """
    try:
        result = await storage.rebuild_indexes()
        # If a fresh/empty snapshot is encountered, attempt an authenticated
        # local encrypted backup restore before accepting an empty database.
        # Telegram chat history itself cannot be replayed by the Bot API.
        if result.get("loaded", 0) == 0 and backup_service is not None and backup_service.enabled:
            try:
                restored = backup_service.restore_latest_backup()
                if restored is not None:
                    result = await storage.rebuild_indexes()
                    result["backup_restored"] = True
                    result["backup_records"] = restored.get("records", 0)
            except Exception as restore_error:
                logger.error("Encrypted backup recovery did not complete: %s", type(restore_error).__name__)
                result["backup_restore_error"] = type(restore_error).__name__
                if owner_notifier:
                    await owner_notifier(
                        "⚠️ Local snapshot was empty/unavailable and encrypted backup recovery failed. "
                        "The bot will start with the records that could be loaded; check /admin backup and VPS disk."
                    )
        if result["corrupt"] > 0 and owner_notifier:
            await owner_notifier(
                f"⚠️ Storage recovery: {result['corrupt']} record(s) were "
                f"corrupt and skipped. {result['loaded']} loaded successfully."
            )
        return result
    except Exception as e:
        logger.error("Fatal error during index rebuild, booting empty: %s", e)
        if owner_notifier:
            await owner_notifier(
                "🚨 Storage failed to load at startup. Bot is running with "
                "an EMPTY index. Check logs and /admin -> Storage."
            )
        return {"loaded": 0, "corrupt": 0, "fatal": str(e)}



class ActiveGiveawayRestoreRequired(RuntimeError):
    """Raised when a guarded migration has no recovered active giveaway."""


def ensure_active_giveaway_restore(
    active_giveaways,
    *,
    required: bool,
    expected_count: int | None = None,
) -> None:
    """Prevent polling when active giveaways are missing or count differs."""
    actual_count = len(active_giveaways)
    if required and actual_count == 0:
        raise ActiveGiveawayRestoreRequired(
            "REQUIRE_ACTIVE_GIVEAWAY_RESTORE is enabled, but no active giveaway "
            "was recovered. Restore the verified persistent snapshot or encrypted backup."
        )
    if expected_count is not None and actual_count != expected_count:
        raise ActiveGiveawayRestoreRequired(
            f"Expected {expected_count} active giveaway(s), but recovered {actual_count}. "
            "Polling remains blocked to protect existing campaigns."
        )
