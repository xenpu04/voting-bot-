"""
services/background_tasks.py
Periodic jobs registered on the PTB JobQueue: giveaway auto-end, fallback
membership reconciliation (chat_member events handle supported join/leave
updates; polling covers gaps), and premium expiry sweep.
"""
from __future__ import annotations
import time
import logging
from telegram.ext import ContextTypes
from config import CONFIG
from services.membership_service import get_vote_required_channels
from utils.formatting import esc

logger = logging.getLogger("background")


async def job_auto_end_giveaways(context: ContextTypes.DEFAULT_TYPE):
    giveaway_service = context.bot_data["giveaway_service"]
    winner_service = context.bot_data["winner_service"]
    now = time.time()
    active = await giveaway_service.list_active()
    for g in active:
        end_time = g.data.get("end_time")
        if end_time and now >= end_time:
            ended = await giveaway_service.end_giveaway(g.id, actor_id=g.data["host_id"], reason="auto_end_time_reached")
            if ended is None:
                # Already ended (e.g. the host ended it manually moments
                # ago) — winners were already selected/announced there.
                continue
            creator_sync = context.bot_data.get("creator_sync")
            if creator_sync is not None:
                try:
                    await creator_sync.enqueue_giveaway_state(ended, context.bot)
                except Exception:
                    logger.warning("Creator campaign end projection could not be queued")
            winners = await winner_service.select_winners(g.id, actor_id=g.data["host_id"])
            if isinstance(winners, list) and winners:
                lines = ["🏆 <b>GIVEAWAY ENDED</b>\n▰▰▰▰▰▰▱▱▱▱▱▱\n<i>Congratulations to our winners!</i>\n"]
                for w in winners:
                    lines.append(
                        f"<blockquote>🥇 <b>{esc(w.data['name'])}</b>\n🆔 <code>{w.data['telegram_id']}</code>\n"
                        f"🗳 {w.data.get('votes', 0)} votes</blockquote>"
                    )
                try:
                    await context.bot.send_message(
                        chat_id=g.data["channel_id"], text="\n\n".join(lines), parse_mode="HTML"
                    )
                except Exception as e:
                    logger.warning("Could not announce winners for %s: %s", g.id, e)


async def job_membership_monitor(context: ContextTypes.DEFAULT_TYPE):
    """Fallback poll for required-channel membership changes.

    The chat_member handler applies changes as soon as Telegram reports them.
    This sweep reconciles any missed updates and runs for every host tier.
    Membership is checked once per voter per giveaway, even when Multi Vote
    lets the voter cast votes for several contestants.
    """
    giveaway_service = context.bot_data["giveaway_service"]
    vote_service = context.bot_data["vote_service"]
    membership_service = context.bot_data["membership_service"]
    notifications = context.bot_data["notifications"]
    contestant_service = context.bot_data.get("contestant_service")

    active = await giveaway_service.list_active()
    for giveaway in active:
        required = get_vote_required_channels(giveaway, CONFIG.required_channel)
        if not required:
            continue

        votes = await vote_service.records.find("VOTE", giveaway_id=giveaway.id)
        by_voter: dict[int, list] = {}
        for vote in votes:
            if vote.status in {"valid", "deducted"}:
                voter_id = int(vote.data.get("voter_id") or 0)
                if voter_id:
                    by_voter.setdefault(voter_id, []).append(vote)

        for voter_id in by_voter:
            try:
                async with vote_service.membership_reconcile_lock(giveaway.id, voter_id):
                    voter_votes = await vote_service.records.find(
                        "VOTE", giveaway_id=giveaway.id, voter_id=voter_id
                    )
                    voter_votes = [v for v in voter_votes if v.status in {"valid", "deducted"}]
                    if not voter_votes:
                        continue

                    membership_status, _details = await membership_service.check_membership_of_all(
                        voter_id, required
                    )
                    # An API error is not proof of leaving. Fail closed and retry
                    # on the next sweep rather than changing the vote count.
                    if membership_status == "unknown":
                        continue

                    for vote in voter_votes:
                        participant_id = str(vote.data.get("participant_id") or "")
                        changed = None
                        if vote.status == "valid" and membership_status == "not_member":
                            changed = await vote_service.deduct_for_membership_leave(
                                giveaway.id, voter_id, participant_id
                            )
                        elif vote.status == "deducted" and membership_status == "member":
                            changed = await vote_service.restore_after_membership_rejoin(
                                giveaway.id, voter_id, participant_id
                            )
                        if changed is None:
                            continue

                        if contestant_service is not None:
                            try:
                                await contestant_service.refresh_card(context.bot, participant_id)
                            except Exception:
                                logger.warning("Could not refresh vote card after membership sweep")
                        participant = await vote_service.records.get(participant_id)
                        if participant is not None:
                            contestant_id = int(participant.data.get("telegram_id") or 0)
                            if contestant_id:
                                if changed.status == "deducted":
                                    await notifications.vote_deducted(
                                        contestant_id, giveaway.data.get("title", "")
                                    )
                                else:
                                    await notifications.vote_restored(
                                        contestant_id, giveaway.data.get("title", "")
                                    )
            except Exception as exc:
                logger.warning(
                    "Membership reconciliation failed for giveaway %s, voter %s: %s",
                    giveaway.id, voter_id, type(exc).__name__,
                )
                continue


async def _retry_pending_name_review_notifications(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Retry undelivered Owner/host DMs for cases still awaiting review.

    AI provider capacity can keep an entry queued; that must not keep its
    human reviewers uninformed. Retry missing private DMs on a separate
    five-minute cadence and never resend to reviewers already reached.
    """
    participant_service = context.bot_data.get("participant_service")
    notifier = context.bot_data.get("moderation_event_notifier")
    giveaway_service = context.bot_data.get("giveaway_service")
    if participant_service is None or notifier is None or giveaway_service is None:
        return

    now = time.time()
    try:
        pending = await participant_service.records.list("PARTICIPANT", status="pending_review")
    except Exception:
        logger.exception("Could not load pending moderation cases for reviewer notification retry")
        return

    from types import SimpleNamespace
    for participant in pending:
        data = participant.data
        notification_pending = data.get("moderation_review_notification_pending")
        if notification_pending is None:
            # Older records created by the previous capacity-only path never
            # stored a reviewer notification receipt. Recover those queued
            # cases without resending cards for old human-review cases.
            notification_pending = bool(data.get("moderation_retry_pending"))
        if not notification_pending:
            continue
        if float(data.get("moderation_review_notify_after", 0) or 0) > now:
            continue

        giveaway_id = str(data.get("giveaway_id") or "")
        giveaway = await giveaway_service.get(giveaway_id) if giveaway_id else None
        if giveaway is None:
            continue

        host_id = int(giveaway.data.get("host_id", 0) or 0)
        owner_id = int(notifier.owner_id)
        expected = {owner_id} if owner_id > 0 else set()
        if host_id > 0:
            expected.add(host_id)
        delivered = {int(item) for item in (data.get("moderation_review_notified_to") or [])}
        missing = expected - delivered
        if not missing:
            await participant_service.records.update(
                participant.id,
                data={
                    "moderation_review_notification_pending": False,
                    "moderation_review_notify_after": 0,
                },
            )
            continue

        user_id = int(data.get("telegram_id", 0) or 0)
        if user_id <= 0:
            continue
        user_stub = SimpleNamespace(
            id=user_id,
            username=data.get("username"),
            first_name=str(data.get("name") or "Telegram user"),
            last_name="",
            language_code=None,
        )
        try:
            newly_delivered = await notifier.notify_name_manual_review(
                user=user_stub,
                giveaway_id=giveaway_id,
                giveaway_title=str(giveaway.data.get("title") or "Giveaway"),
                submitted_name=str(data.get("name") or ""),
                participant_id=participant.id,
                category=str(data.get("moderation_detail") or "AI result remains queued for review"),
                host_id=host_id,
                skip_chat_ids=delivered,
                include_log=False,
            )
        except Exception:
            logger.exception(
                "Could not retry reviewer DM for participant %s in giveaway %s",
                participant.id, giveaway_id,
            )
            newly_delivered = []

        delivered.update(int(item) for item in newly_delivered)
        still_missing = expected - delivered
        attempts = int(data.get("moderation_review_notification_attempts", 0) or 0) + 1
        await participant_service.records.update(
            participant.id,
            data={
                "moderation_review_notified_to": sorted(delivered),
                "moderation_review_notification_pending": bool(still_missing),
                "moderation_review_notify_after": now + 300 if still_missing else 0,
                "moderation_review_notification_attempts": attempts,
            },
        )
        logger.info(
            "Moderation reviewer notification retry for %s: delivered=%d missing=%d",
            participant.id, len(delivered), len(still_missing),
        )


async def job_retry_name_moderation(context: ContextTypes.DEFAULT_TYPE):
    """Retry only provider-capacity/network holds; true ambiguity stays human-reviewed."""
    participant_service = context.bot_data.get("participant_service")
    if participant_service is None:
        return
    try:
        updates = await participant_service.retry_capacity_limited_reviews(limit=2)
    except Exception:
        logger.exception("Deferred participant-name moderation retry failed")
        await _retry_pending_name_review_notifications(context)
        return
    # Process old/current pending cases only after the AI attempt, so an
    # entry that auto-approves on this pass does not receive a stale review card.
    await _retry_pending_name_review_notifications(context)

    creator_sync = context.bot_data.get("creator_sync")
    contestant_service = context.bot_data.get("contestant_service")
    community = context.bot_data.get("community_service")
    owner_id = context.bot_data.get("owner_id")

    from types import SimpleNamespace
    for participant, status in updates:
        telegram_id = int(participant.data.get("telegram_id", 0) or 0)
        giveaway_id = str(participant.data.get("giveaway_id") or "")
        giveaway_service = context.bot_data.get("giveaway_service")
        giveaway = await giveaway_service.get(giveaway_id) if giveaway_service and giveaway_id else None
        giveaway_title = str(giveaway.data.get("title") or "Giveaway") if giveaway else "Giveaway"

        user_stub = SimpleNamespace(
            id=telegram_id,
            username=participant.data.get("username"),
            first_name="Telegram user",
            last_name="",
            language_code=None,
            full_name="Telegram user",
        )
        creator_status = "pending_review" if status == "manual_review" else status
        if creator_sync is not None and status != "manual_review":
            try:
                await creator_sync.enqueue_participant(giveaway_id, participant, user_stub, creator_status)
            except Exception:
                logger.warning("Creator participant sync failed after moderation re-check")

        if status == "manual_review":
            # The initial pending-review notification may already have been
            # delivered while the AI provider was busy. Retry only missing
            # reviewer DMs rather than sending duplicate cards.
            if giveaway is not None and telegram_id:
                try:
                    await _retry_pending_name_review_notifications(context)
                except Exception:
                    logger.exception("Could not complete reviewer notification for exhausted AI review")
            latest = await participant_service.records.get(participant.id)
            reviewers_pending = bool(
                latest and latest.data.get("moderation_review_notification_pending")
            )
            message = (
                f"🛡 Your entry for <b>{esc(giveaway_title)}</b> needs a final human review "
                "because the AI could not reach a reliable decision. "
                + (
                    "The host/Owner review DM has been delivered."
                    if not reviewers_pending else
                    "The Bot is still retrying delivery of the host/Owner review DM."
                )
            )
        elif status == "approved":
            published = False
            if contestant_service is not None:
                try:
                    published = await contestant_service.publish_if_needed(
                        context.bot, giveaway_id, participant.id
                    )
                except Exception:
                    logger.exception("Approved contestant publish failed after moderation re-check")
            if community is not None:
                try:
                    await community.qualify_referral(telegram_id)
                    await community.claim_mission(telegram_id, "first_entry")
                except Exception:
                    pass
            message = (
                f"✅ Your entry for <b>{esc(giveaway_title)}</b> has been approved "
                "after an automatic safety re-check. "
                + (
                    "Your voting card is now available."
                    if published else
                    "The voting-channel card is still being delivered; the host and Owner have been notified and the Bot will retry."
                )
            )
        elif status in {"rejected", "severe_rejected"}:
            message = (
                f"❌ Your entry for <b>{esc(giveaway_title)}</b> could not be approved "
                "after an automatic safety re-check. Please use the entry's Resubmit option "
                "with a different display name."
            )
            if status == "severe_rejected" and owner_id:
                try:
                    await context.bot.send_message(
                        chat_id=owner_id,
                        text=(
                            "🚨 <b>HIGH-RISK NAME-MODERATION RESULT</b>\n\n"
                            f"Giveaway: {esc(giveaway_title)}\n"
                            f"Giveaway ID: <code>{esc(giveaway_id)}</code>\n"
                            f"Participant ID: <code>{esc(participant.id)}</code>\n"
                            f"Telegram ID: <code>{telegram_id}</code>\n"
                            "Action: entry rejected only; account not banned or blocked."
                        ),
                        parse_mode="HTML",
                    )
                except Exception:
                    logger.warning("Could not deliver deferred severe-moderation alert to Owner")

        if telegram_id:
            try:
                await context.bot.send_message(
                    chat_id=telegram_id,
                    text=message,
                    parse_mode="HTML",
                )
            except Exception:
                # A user may have blocked the Bot or closed the DM.
                pass


async def job_retry_contestant_publications(context: ContextTypes.DEFAULT_TYPE):
    """Retry approved contestant cards whose earlier Telegram post failed."""
    contestant_service = context.bot_data.get("contestant_service")
    if contestant_service is None:
        return
    try:
        published = await contestant_service.retry_failed_publications(context.bot, limit=10)
        if published:
            logger.info("Retried and published %d approved contestant card(s)", published)
    except Exception:
        logger.exception("Failed to retry approved contestant channel publications")


async def job_premium_expiry(context: ContextTypes.DEFAULT_TYPE):
    premium_service = context.bot_data["premium_service"]
    notifications = context.bot_data["notifications"]

    newly_expired = await premium_service.check_and_expire_all()
    for acc in newly_expired:
        try:
            await notifications.premium_expired(acc.data["user_id"])
        except Exception as e:
            logger.warning("Could not notify user %s of expiry: %s", acc.data.get("user_id"), e)


async def job_premium_expiry_warnings(context: ContextTypes.DEFAULT_TYPE):
    """Spec 52: warn at 7/3/1 days before expiry, without spamming or firing
    stale warnings after a renewal (handled in PremiumService)."""
    premium_service = context.bot_data["premium_service"]
    notifications = context.bot_data["notifications"]

    from utils.formatting import fmt_time
    import time as _time

    due = await premium_service.accounts_needing_expiry_warning()
    for acc, threshold, covered in due:
        remaining_days = max(1, round((acc.data.get("expires_at", 0) - _time.time()) / 86400))
        try:
            await notifications.premium_expiry_warning(
                acc.data["user_id"], remaining_days, fmt_time(acc.data.get("expires_at"))
            )
        except Exception as e:
            logger.warning("Could not send expiry warning to %s: %s", acc.data.get("user_id"), e)
        await premium_service.mark_warned(acc.id, covered)


async def job_cleanup_expired_giveaways(context: ContextTypes.DEFAULT_TYPE):
    """Deletes giveaways that ended more than 3 days ago, plus their
    participants/votes/contestant-publish claims/audit entries — see
    services/cleanup_service.py. Runs every 6h; deleting is cheap and
    idempotent so there's no harm checking often, and a host who just
    ended a giveaway never has to wait long before it's swept once it
    crosses the 3-day mark."""
    cleanup_service = context.bot_data.get("cleanup_service")
    if cleanup_service is None:
        return
    result = await cleanup_service.sweep_expired_giveaways()
    if result["giveaways_deleted"]:
        logger.info(
            "Cleanup sweep: deleted %d ended giveaway(s), %d related record(s).",
            result["giveaways_deleted"], result["related_records_deleted"],
        )


async def job_creator_startup_reconciliation(context: ContextTypes.DEFAULT_TYPE):
    """Rebuild Creator's complete read projection from Bot-authoritative records.

    The Bot and Creator services can restart a few seconds apart. This delayed
    pass waits for Creator's schema migration, then replays every retained
    active/ended campaign, participants, current vote snapshots and valid
    named vote details through the durable idempotent outbox.
    """
    creator_sync = context.bot_data.get("creator_sync")
    records = context.bot_data.get("records")
    if creator_sync is None or not creator_sync.enabled or records is None:
        return

    try:
        campaigns = await records.list("GIVEAWAY")
    except Exception:
        logger.exception("Could not load Bot-authoritative campaigns for Creator reconciliation.")
        return

    retained = [
        item for item in campaigns
        if str(item.data.get("state") or item.status or "").upper() in {"ACTIVE", "ENDED"}
    ]
    retained.sort(key=lambda item: (item.created_at, item.id))

    campaign_count = participant_count = vote_snapshot_count = vote_detail_count = 0
    failed = 0
    for giveaway in retained:
        try:
            result = await creator_sync.enqueue_giveaway_snapshot(
                giveaway, context.bot, records
            )
            campaign_count += 1
            participant_count += result["participants"]
            vote_snapshot_count += result["vote_snapshots"]
            vote_detail_count += result["vote_details"]
        except Exception:
            failed += 1
            logger.exception(
                "Could not queue full Creator reconciliation for giveaway %s.",
                giveaway.id,
            )

    logger.info(
        "Creator full reconciliation queued: %d/%d campaigns, %d participants, "
        "%d authoritative vote snapshots, %d valid vote details; failures=%d.",
        campaign_count, len(retained), participant_count,
        vote_snapshot_count, vote_detail_count, failed,
    )


def register_jobs(application) -> None:
    jq = application.job_queue
    # The storage snapshot is restored in post_init before jobs are registered.
    # This first sweep resumes overdue auto-end decisions shortly after restart.
    jq.run_repeating(job_auto_end_giveaways, interval=60, first=5, name="auto_end_giveaways")
    jq.run_repeating(job_retry_name_moderation, interval=60, first=20, name="retry_name_moderation_capacity")
    jq.run_repeating(
        job_retry_contestant_publications,
        interval=120,
        first=45,
        name="retry_contestant_publications",
    )
    jq.run_repeating(job_membership_monitor, interval=300, first=30, name="membership_monitor")
    jq.run_repeating(job_premium_expiry, interval=3600, first=60, name="premium_expiry")
    jq.run_repeating(job_premium_expiry_warnings, interval=21600, first=90, name="premium_expiry_warnings")
    jq.run_repeating(job_cleanup_expired_giveaways, interval=21600, first=120, name="cleanup_expired_giveaways")
    # Run after the Creator service has had time to finish its own container
    # restart and additive schema migration during a coordinated rollout.
    jq.run_once(job_creator_startup_reconciliation, when=90, name="creator_startup_reconciliation")
    from config import CONFIG
    if CONFIG.backup_encryption_key:
        jq.run_repeating(
            job_encrypted_backup,
            interval=max(3600, CONFIG.backup_interval_hours * 3600),
            first=60,
            name="encrypted_snapshot_backup",
        )
    if CONFIG.health_monitor_enabled:
        jq.run_repeating(
            job_vps_health_check,
            interval=CONFIG.health_check_interval_seconds,
            first=30,
            name="vps_health_monitor",
        )


async def job_encrypted_backup(context: ContextTypes.DEFAULT_TYPE):
    """Create periodic encrypted snapshots; Telegram upload is off-VPS copy."""
    service = context.bot_data.get("backup_service")
    if service is None or not service.enabled:
        return
    try:
        result = await service.create_backup(upload_to_telegram=True)
        audit = context.bot_data.get("audit_service")
        if audit:
            await audit.log(
                "backup_created", 0,
                details={"filename": result["filename"], "remote_uploaded": result["remote_uploaded"]},
            )
        logger.info("Encrypted backup created: %s (remote=%s)", result["filename"], result["remote_uploaded"])
        if not result["remote_uploaded"]:
            await context.bot.send_message(
                chat_id=context.bot_data["owner_id"],
                text=(
                    "⚠️ ZEVIX created a local encrypted backup, but the off-VPS Telegram upload failed. "
                    "Check that the bot can post documents in the private storage chat and run /admin backup now."
                ),
            )
    except Exception as exc:
        logger.exception("Scheduled encrypted backup failed")
        try:
            await context.bot.send_message(
                chat_id=context.bot_data["owner_id"],
                text=f"⚠️ ZEVIX encrypted backup failed ({type(exc).__name__}). Check /admin backup and VPS logs.",
            )
        except Exception:
            pass


async def job_vps_health_check(context: ContextTypes.DEFAULT_TYPE):
    service = context.bot_data.get("health_monitor")
    if service is None:
        return
    try:
        await service.check_and_alert()
    except Exception:
        logger.exception("VPS health monitor check failed")
