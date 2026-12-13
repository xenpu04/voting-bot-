"""Register persistent business jobs on PTB's JobQueue."""
from __future__ import annotations
import logging
from datetime import timedelta

logger = logging.getLogger("background_tasks")


async def _auto_end_giveaways(context):
    bot_data = context.application.bot_data
    giveaway_service = bot_data["giveaway_service"]
    winner_service = bot_data["winner_service"]
    now = __import__("time").time()
    active = await giveaway_service.list_active()
    for giveaway in active:
        end_time = giveaway.data.get("end_time")
        if not end_time or float(end_time) > now:
            continue
        ended = await giveaway_service.end_giveaway(giveaway.id, 0, reason="scheduled_end")
        if ended is None:
            continue
        try:
            winners = await winner_service.select_winners(giveaway.id, 0)
            if isinstance(winners, dict) and winners.get("needs_host_selection"):
                await context.bot.send_message(
                    chat_id=giveaway.data["host_id"],
                    text=f"Giveaway {giveaway.data.get('title')} ended in a tie. Please use /dashboard to select the winner.",
                )
                continue
            if not winners:
                await context.bot.send_message(
                    chat_id=giveaway.data["channel_id"],
                    text=f"🏁 <b>{giveaway.data.get('title', 'Giveaway')}</b> has ended. No eligible winners were found.",
                    parse_mode="HTML",
                )
                continue
            lines = [f"🏆 <b>{giveaway.data.get('title', 'Giveaway')} — RESULTS</b>"]
            for index, winner in enumerate(winners, 1):
                lines.append(f"{index}. <b>{winner.data.get('name', 'Winner')}</b> · {winner.data.get('votes', 0)} votes")
            await context.bot.send_message(chat_id=giveaway.data["channel_id"], text="\n".join(lines), parse_mode="HTML")
            creator_sync = bot_data.get("creator_sync")
            if creator_sync:
                await creator_sync.enqueue_giveaway_state(ended, context.bot)
        except Exception:
            logger.exception("Scheduled end failed for giveaway %s", giveaway.id)


async def _premium_expiry(context):
    premium = context.application.bot_data["premium_service"]
    notifications = context.application.bot_data["notifications"]
    newly_expired = await premium.check_and_expire_all()
    for account in newly_expired:
        await notifications.premium_expired(account.data["user_id"])
    due = await premium.accounts_needing_expiry_warning()
    from utils.formatting import fmt_time
    for account, days, all_crossed in due:
        await notifications.premium_expiry_warning(account.data["user_id"], days, fmt_time(account.data["expires_at"]))
        await premium.mark_warned(account.id, all_crossed)


async def _backup(context):
    backup = context.application.bot_data.get("backup_service")
    if backup is None or not backup.enabled:
        return
    try:
        await backup.create_backup(upload_to_telegram=True)
    except Exception:
        logger.exception("Scheduled encrypted backup failed")


async def _health(context):
    health = context.application.bot_data.get("health_monitor")
    if health is not None:
        await health.check_and_alert()


async def _cleanup(context):
    cleanup = context.application.bot_data.get("cleanup_service")
    if cleanup is not None:
        await cleanup.sweep_expired_giveaways()


async def _creator_outbox(context):
    sync = context.application.bot_data.get("creator_sync")
    if sync is not None:
        await sync.flush_pending()


def register_jobs(application) -> None:
    """Schedule background jobs. PTB JobQueue is an explicit runtime dependency."""
    queue = application.job_queue
    if queue is None:
        raise RuntimeError("JobQueue missing. Install python-telegram-bot[job-queue].")
    queue.run_repeating(_auto_end_giveaways, interval=30, first=10, name="auto_end_giveaways")
    queue.run_repeating(_premium_expiry, interval=3600, first=60, name="premium_expiry")
    queue.run_repeating(_backup, interval=max(3600, 3600), first=120, name="encrypted_backup")
    queue.run_repeating(_health, interval=300, first=30, name="health_monitor")
    queue.run_repeating(_cleanup, interval=3600, first=600, name="ended_giveaway_cleanup")
    queue.run_repeating(_creator_outbox, interval=5, first=15, name="creator_outbox")
