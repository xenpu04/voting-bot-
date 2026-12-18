"""
services/contestant_service.py

Publishes an APPROVED participant as a contestant profile in the voting
channel. This is the piece that was entirely missing from the previous
build: approval only ever updated a database row and DMed the participant
— the contestant stayed invisible inside the bot, so nobody could vote for
them. /publish existed as a manual host command, but nothing called it
automatically on approval.

Idempotency: publishing is guarded by an atomic find-or-create on a
CONTESTANT_PUBLISH record keyed by participant_id (see
storage/telegram_storage.py:save_if_unique, which takes the write lock
for the whole check-then-write). This means:
  - two concurrent approvals of the same participant (double-tapped
    Approve, or an auto-approve racing a manual override) can only ever
    result in ONE channel post
  - a bot restart, a repeated background scan, or calling publish() again
    for an already-published contestant is always a safe no-op
  - the manual /publish (bulk "catch up") path and the automatic
    on-approval path share this exact same function, so there is one
    authoritative implementation, not two competing ones
"""
from __future__ import annotations
import asyncio
import logging
import time
from telegram import Bot
from telegram.error import TelegramError
from storage.record_manager import RecordManager
from services.giveaway_service import GiveawayService
from services.participant_service import ParticipantService
from services.leaderboard import LeaderboardService
from config import CONFIG
from utils.formatting import participant_card, esc
from utils.keyboards import vote_button, disqualified_vote_button

logger = logging.getLogger("contestant_service")


class ContestantService:
    def __init__(self, records: RecordManager, giveaway_service: GiveawayService, participant_service: ParticipantService):
        self.records = records
        self.giveaway_service = giveaway_service
        self.participant_service = participant_service
        self.leaderboard = LeaderboardService(records)
        self._leaderboard_locks: dict[str, asyncio.Lock] = {}

    async def remove_published_entry(self, bot: Bot, participant_id: str) -> bool:
        """Remove a rejected participant's public voting-channel message.

        The PARTICIPANT record is retained as an audit trail; only its live
        publication flags are changed. Missing/already-deleted Telegram posts
        are treated as successfully absent. Other Telegram failures are
        logged and reported as False so the moderator sees that cleanup failed.
        """
        participant = await self.records.get(participant_id)
        if participant is None or participant.type != "PARTICIPANT":
            return False

        channel_id = participant.data.get("channel_id")
        message_id = participant.data.get("message_id")
        removed = not (channel_id and message_id)
        if channel_id and message_id:
            try:
                await bot.delete_message(chat_id=channel_id, message_id=message_id)
                removed = True
            except TelegramError as exc:
                error_text = str(exc).lower()
                if "message to delete not found" in error_text or "message_id_invalid" in error_text:
                    removed = True
                else:
                    logger.warning(
                        "Could not remove rejected contestant post %s from channel %s: %s",
                        participant_id, channel_id, exc,
                    )
                    removed = False

        # Preserve the identifiers for audit/debugging while marking the
        # entry as no longer published. Rejection status remains authoritative
        # for vote and winner eligibility.
        await self.records.update(
            participant_id,
            data={
                "published": False,
                "removed_from_channel": removed,
                "removed_channel_id": channel_id,
                "removed_message_id": message_id,
            },
        )
        claims = await self.records.find("CONTESTANT_PUBLISH", participant_id=participant_id)
        for claim in claims:
            await self.records.update(
                claim.id,
                status="removed" if removed else "remove_failed",
                data={"removed_at": time.time()},
            )
        await self.refresh_live_leaderboard(bot, str(participant.data.get("giveaway_id") or ""))
        return removed

    async def _mark_publication_failed(self, bot: Bot, claim, giveaway, participant, error: Exception) -> None:
        """Persist a retryable post failure and notify the Owner/host once."""
        attempts = int(claim.data.get("attempts", 0) or 0) + 1
        retry_delay = min(3600, 60 * (2 ** min(attempts - 1, 6)))
        first_notice = not bool(claim.data.get("failure_notified"))
        await self.records.update(
            claim.id,
            status="failed",
            data={
                "attempts": attempts,
                "retry_after": time.time() + retry_delay,
                "last_error_type": type(error).__name__,
                "failure_notified": True,
            },
        )
        await self.records.update(
            participant.id,
            data={"published": False, "publish_error_type": type(error).__name__},
        )

        if not first_notice:
            return
        host_id = int(giveaway.data.get("host_id", 0) or 0)
        destinations = []
        if CONFIG.owner_id:
            destinations.append(int(CONFIG.owner_id))
        if host_id > 0 and host_id not in destinations:
            destinations.append(host_id)
        message = (
            "⚠️ <b>CONTESTANT CARD NOT PUBLISHED</b>\n\n"
            f"🎁 <b>Giveaway:</b> {esc(giveaway.data.get('title') or 'Giveaway')}\n"
            f"🧾 <b>Giveaway ID:</b> <code>{esc(giveaway.id)}</code>\n"
            f"🆔 <b>Participant ID:</b> <code>{esc(participant.id)}</code>\n\n"
            "The entry is approved, but Telegram did not accept the public voting-channel post. "
            "Check that the Bot is an administrator with permission to post messages in the giveaway channel. "
            "The Bot will retry automatically."
        )
        for destination in destinations:
            try:
                await bot.send_message(chat_id=destination, text=message, parse_mode="HTML")
            except TelegramError as exc:
                logger.warning(
                    "Could not notify %s about failed contestant post %s: %s",
                    destination, participant.id, exc,
                )

    async def publish_if_needed(
        self,
        bot: Bot,
        giveaway_id: str,
        participant_id: str,
        *,
        force_retry: bool = False,
    ) -> bool:
        """Publish one approved contestant exactly once, retrying failed sends safely.

        A failed Telegram send leaves a unique claim in FAILED state. It can
        be atomically reclaimed after its backoff (or by a host catch-up run),
        instead of remaining a permanent find-or-create no-op.
        """
        participant = await self.records.get(participant_id)
        if participant is None or participant.type != "PARTICIPANT":
            return False
        if participant.status != "approved":
            return False
        if participant.data.get("published"):
            return False

        giveaway = await self.giveaway_service.get(giveaway_id)
        if giveaway is None or str(giveaway.data.get("state") or "").upper() != "ACTIVE":
            return False

        claim, created = await self.records.save_if_unique(
            "CONTESTANT_PUBLISH",
            unique_fields={"participant_id": participant_id},
            data={"participant_id": participant_id, "giveaway_id": giveaway_id},
            status="pending",
        )
        if not created:
            if claim.status != "failed":
                return False
            retry_after = float(claim.data.get("retry_after", 0) or 0)
            if not force_retry and retry_after > time.time():
                return False
            reclaimed = await self.records.try_transition(
                claim.id,
                "failed",
                "pending",
                data={"last_retry_at": time.time()},
            )
            if reclaimed is None:
                return False
            claim = reclaimed

        channel_id = giveaway.data.get("channel_id")
        if not channel_id:
            await self._mark_publication_failed(
                bot, claim, giveaway, participant, ValueError("Giveaway has no voting channel ID")
            )
            return False

        channel_title = None
        channel_url = None
        try:
            channel = await bot.get_chat(channel_id)
            channel_title = getattr(channel, "title", None) or getattr(channel, "username", None)
            username = getattr(channel, "username", None)
            if username:
                channel_url = f"https://t.me/{username}"
            else:
                invite_link = getattr(channel, "invite_link", None)
                if invite_link and str(invite_link).startswith("https://t.me/"):
                    channel_url = str(invite_link)
        except Exception:
            # Channel metadata is optional; posting to the saved channel ID
            # remains authoritative.
            logger.debug("Channel link unavailable for giveaway %s", giveaway_id)

        try:
            msg = await bot.send_message(
                chat_id=channel_id,
                text=participant_card(
                    participant.data["name"],
                    participant.data["telegram_id"],
                    participant.data.get("votes", 0),
                    channel_url=channel_url,
                    channel_title=channel_title,
                ),
                parse_mode="HTML",
                reply_markup=vote_button(
                    giveaway_id,
                    participant_id,
                    participant.data.get("votes", 0),
                    getattr(bot, "username", None),
                ),
            )
        except Exception as exc:
            logger.warning(
                "Failed to publish contestant %s to channel %s: %s",
                participant_id, channel_id, exc,
            )
            await self._mark_publication_failed(bot, claim, giveaway, participant, exc)
            return False

        await self.records.update(
            claim.id,
            status="done",
            data={
                "message_id": msg.message_id,
                "retry_after": 0,
                "last_error_type": None,
            },
        )
        await self.participant_service.records.update(
            participant_id,
            data={
                "published": True,
                "channel_id": channel_id,
                "channel_title": channel_title or "",
                "channel_url": channel_url or "",
                "message_id": msg.message_id,
                "publish_error_type": None,
            },
        )
        await self.refresh_live_leaderboard(bot, giveaway_id)
        return True

    async def retry_failed_publications(
        self,
        bot: Bot,
        now: float | None = None,
        limit: int = 10,
    ) -> int:
        """Retry due failed contestant-card sends without touching live votes."""
        current_time = time.time() if now is None else float(now)
        claims = await self.records.list("CONTESTANT_PUBLISH", status="failed")
        due = [
            claim for claim in claims
            if float(claim.data.get("retry_after", 0) or 0) <= current_time
        ]
        due.sort(key=lambda claim: float(claim.data.get("retry_after", 0) or 0))
        published = 0
        for claim in due[:max(1, min(int(limit), 20))]:
            giveaway_id = str(claim.data.get("giveaway_id") or "")
            participant_id = str(claim.data.get("participant_id") or "")
            if giveaway_id and participant_id:
                if await self.publish_if_needed(
                    bot, giveaway_id, participant_id, force_retry=True
                ):
                    published += 1
        return published

    async def publish_all_pending(self, bot: Bot, giveaway_id: str) -> int:
        """Catch-up publish for any approved-but-not-yet-published entries
        (e.g. approvals that happened before this feature existed, or a
        channel-permission failure that needs retrying). Safe to call as
        often as needed — already-published contestants are always
        no-ops."""
        approved = await self.participant_service.list_for_giveaway(giveaway_id, status="approved")
        count = 0
        for p in approved:
            if await self.publish_if_needed(bot, giveaway_id, p.id, force_retry=True):
                count += 1
        return count

    # ------------------------------------------------------------------
    # Live vote-count refresh
    # ------------------------------------------------------------------
    async def refresh_card(self, bot: Bot, participant_id: str) -> bool:
        """Re-syncs the Vote button on a published contestant's channel
        card with their current vote count.

        Bug fixed: cast_vote (the public Vote button) always kept its own
        card in sync because it edits the exact message the tapped
        callback_query came from — but every OTHER path that changes a
        participant's vote count (host /addvote, /removevote, /undo, and
        the membership-leave/rejoin deduction+restoration in
        services/background_tasks.job_membership_monitor) only ever wrote
        the new total to storage. None of them touched the channel
        message, so the "Vote - N" button shown to everyone silently went
        stale the moment a host adjusted votes manually or a voter left
        the required channel. Every one of those call sites should call
        this right after mutating votes.

        No-op (never raises) if the participant was never published, or
        if the channel post is gone/uneditable (e.g. deleted, or the bot
        lost Post/Edit rights) — vote totals themselves are already
        correct in storage regardless of whether the card can be
        refreshed, so a display-refresh failure must never surface as an
        error to the caller.
        """
        participant = await self.records.get(participant_id)
        if participant is None or participant.type != "PARTICIPANT":
            return False

        # The aggregate board must refresh even when this entry has no
        # individual channel card (for example, a host manually adds votes).
        giveaway_id = str(participant.data.get("giveaway_id") or "")
        if giveaway_id:
            await self.refresh_live_leaderboard(bot, giveaway_id)

        channel_id = participant.data.get("channel_id")
        message_id = participant.data.get("message_id")
        if not channel_id or not message_id:
            return False  # no individual contestant card to refresh

        votes = await self.leaderboard.vote_count(giveaway_id, participant_id) if giveaway_id else 0
        try:
            await bot.edit_message_reply_markup(
                chat_id=channel_id,
                message_id=message_id,
                reply_markup=vote_button(giveaway_id, participant_id, votes, getattr(bot, "username", None)),
            )
        except TelegramError as e:
            logger.warning(
                "Could not refresh vote card for participant %s in channel %s: %s",
                participant_id, channel_id, e,
            )
            return False
        return True

    async def refresh_live_leaderboard(self, bot: Bot, giveaway_id: str) -> bool:
        """Create or edit the one persistent Top 3 post for this giveaway."""
        if not giveaway_id:
            return False
        lock = self._leaderboard_locks.setdefault(str(giveaway_id), asyncio.Lock())
        async with lock:
            giveaway = await self.giveaway_service.get(giveaway_id)
            if giveaway is None:
                return False
            channel_id = giveaway.data.get("channel_id")
            if not channel_id:
                return False

            message_id = giveaway.data.get("live_leaderboard_message_id")
            saved_channel_id = giveaway.data.get("live_leaderboard_channel_id")
            ranked = await self.leaderboard.top(giveaway_id, limit=1)
            if not ranked and not message_id:
                return False

            text = await self.leaderboard.live_text(
                giveaway_id, str(giveaway.data.get("title") or "Giveaway")
            )
            if message_id and str(saved_channel_id or channel_id) == str(channel_id):
                try:
                    await bot.edit_message_text(
                        chat_id=channel_id,
                        message_id=int(message_id),
                        text=text,
                        parse_mode="HTML",
                    )
                    return True
                except TelegramError as exc:
                    error_text = str(exc).casefold()
                    if "message is not modified" in error_text:
                        return True
                    if not any(
                        marker in error_text
                        for marker in ("message to edit not found", "message_id_invalid", "message to be edited not found")
                    ):
                        logger.warning(
                            "Could not refresh live leaderboard for giveaway %s: %s",
                            giveaway_id, exc,
                        )
                        return False
                    # Only a confirmed missing message is replaced. Permission,
                    # network and rate-limit failures must not create duplicates.

            try:
                message = await bot.send_message(
                    chat_id=channel_id,
                    text=text,
                    parse_mode="HTML",
                )
            except TelegramError as exc:
                logger.warning(
                    "Could not publish live leaderboard for giveaway %s: %s",
                    giveaway_id, exc,
                )
                return False

            await self.records.update(
                giveaway_id,
                data={
                    "live_leaderboard_message_id": int(message.message_id),
                    "live_leaderboard_channel_id": channel_id,
                },
            )
            return True

    # ------------------------------------------------------------------
    # Disqualify / Undisqualify — live channel card update
    # ------------------------------------------------------------------
    async def _set_disqualified_card(self, bot: Bot, participant_id: str, disqualified: bool) -> bool:
        """Shared implementation for mark_disqualified/mark_requalified.
        Edits BOTH the card text (struck-through name when disqualified)
        and the button (swapped to an inert 'Voting Closed' button, or
        back to the live Vote button) on the participant's published
        channel post. No-op (never raises) if they were never published —
        the disqualified flag on the PARTICIPANT record itself is still
        the real enforcement point (see VoteService.cast_vote); this is
        only the visible channel reflection of it."""
        participant = await self.records.get(participant_id)
        if participant is None or participant.type != "PARTICIPANT":
            return False

        # Keep the aggregate ranking current even if no contestant card exists.
        giveaway_id = str(participant.data.get("giveaway_id") or "")
        if giveaway_id:
            await self.refresh_live_leaderboard(bot, giveaway_id)

        channel_id = participant.data.get("channel_id")
        message_id = participant.data.get("message_id")
        if not channel_id or not message_id:
            return False  # no individual contestant card to update

        votes = await self.leaderboard.vote_count(giveaway_id, participant_id) if giveaway_id else 0
        name = participant.data.get("name", "")
        telegram_id = participant.data.get("telegram_id")

        text = participant_card(
            name,
            telegram_id,
            votes,
            disqualified=disqualified,
            channel_url=participant.data.get("channel_url") or None,
            channel_title=participant.data.get("channel_title") or None,
        )
        markup = (
            disqualified_vote_button(giveaway_id, participant_id)
            if disqualified
            else vote_button(giveaway_id, participant_id, votes, getattr(bot, "username", None))
        )
        try:
            await bot.edit_message_text(
                chat_id=channel_id, message_id=message_id,
                text=text, parse_mode="HTML", reply_markup=markup,
            )
        except TelegramError as e:
            logger.warning(
                "Could not update disqualification card for participant %s in channel %s: %s",
                participant_id, channel_id, e,
            )
            return False
        return True

    async def mark_disqualified(self, bot: Bot, participant_id: str) -> bool:
        """Shows the participant's channel card struck through and swaps
        their Vote button for an inert 'Disqualified' one — called right
        after ParticipantService.disqualify()."""
        return await self._set_disqualified_card(bot, participant_id, disqualified=True)

    async def mark_requalified(self, bot: Bot, participant_id: str) -> bool:
        """Restores the normal (non-struck-through) card and live Vote
        button — called right after ParticipantService.undisqualify()."""
        return await self._set_disqualified_card(bot, participant_id, disqualified=False)
