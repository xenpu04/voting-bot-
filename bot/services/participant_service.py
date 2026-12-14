"""
services/participant_service.py
Participant registration + moderation outcome handling (spec 14, 20, 21).
"""
from __future__ import annotations
from storage.record_manager import RecordManager
from services.audit_service import AuditService
from services.moderation_pipeline import ModerationPipeline, ModerationOutcome


class ParticipantService:
    def __init__(
        self,
        records: RecordManager,
        audit: AuditService,
        moderation: ModerationPipeline,
        user_ban_service=None,  # accepted for backwards compatibility; deliberately unused
    ):
        self.records = records
        self.audit = audit
        self.moderation = moderation
        # Account-wide bans are intentionally disabled. Severe name matches
        # reject only that one entry and are reported to the owner privately.

    # Statuses that mean "this person already has a live entry" — a
    # REJECTED (or superseded) entry must NEVER count as already-joined.
    # This is the fix for the reported bug: a rejected participant was
    # being told "You have already joined the giveaway" because the old
    # already_registered() matched ANY existing record regardless of
    # status, including rejected ones.
    _ACTIVE_STATUSES = {"approved", "pending_review"}

    async def get_active_entry(self, giveaway_id: str, telegram_id: int):
        """Returns the participant's current live entry (pending or
        approved), or None if they have no live entry — a rejected entry
        does not count as live, so this correctly returns None for someone
        free to (re)submit."""
        existing = await self.records.find(
            "PARTICIPANT", giveaway_id=giveaway_id, telegram_id=telegram_id
        )
        for rec in existing:
            if rec.status in self._ACTIVE_STATUSES:
                return rec
        return None

    async def latest_entry(self, giveaway_id: str, telegram_id: int):
        """Returns the most recent entry regardless of status (including a
        rejected one) — used to show a correct REJECTED message with the
        reason, distinct from an 'already joined' message."""
        existing = await self.records.find(
            "PARTICIPANT", giveaway_id=giveaway_id, telegram_id=telegram_id
        )
        return sorted(existing, key=lambda r: r.created_at)[-1] if existing else None

    async def already_registered(self, giveaway_id: str, telegram_id: int) -> bool:
        return await self.get_active_entry(giveaway_id, telegram_id) is not None

    async def register(
        self,
        giveaway_id: str,
        telegram_id: int,
        name: str,
        identity_text: str | None = None,
    ):
        if await self.already_registered(giveaway_id, telegram_id):
            return None, "already_registered"

        # Screen Telegram-visible profile text together with the submitted
        # entry name. The combined string is assessed but never stored as the
        # participant's public name.
        moderation_input = (identity_text or name).strip()
        name_filter = getattr(self.moderation, "name_filter", None)
        severe_match = (
            name_filter.severe_name_match(moderation_input)
            if name_filter is not None and hasattr(name_filter, "severe_name_match")
            else (
                name_filter.permanent_ban_match(moderation_input)
                if name_filter is not None and hasattr(name_filter, "permanent_ban_match")
                else None
            )
        )

        severe_category = None
        reason = "The display name did not meet the bot's naming rules."
        if severe_match:
            severe_category = (
                name_filter.category_for_match(severe_match)
                if hasattr(name_filter, "category_for_match")
                else "High-risk prohibited-activity category"
            )
            outcome = ModerationOutcome.SEVERE_REJECT
            status = "severe_rejected"
            reason = "A high-risk prohibited display-name category was detected."
        else:
            outcome, _model_reason = await self.moderation.evaluate(moderation_input)
            if outcome in (ModerationOutcome.SEVERE_REJECT, ModerationOutcome.PERMANENT_BAN):
                severe_category = "High-confidence prohibited-activity category (AI moderation)"
                status = "severe_rejected"
                reason = "A high-risk prohibited display-name category was detected."
            else:
                status_map = {
                    ModerationOutcome.APPROVE: "approved",
                    ModerationOutcome.REJECT: "rejected",
                    ModerationOutcome.MANUAL_REVIEW: "pending_review",
                }
                status = status_map[outcome]
                if outcome == ModerationOutcome.REJECT:
                    reason = "This name contains language that is not allowed."
                elif outcome == ModerationOutcome.MANUAL_REVIEW:
                    reason = "This name needs an additional safety review."
                else:
                    reason = "Name approved."

        record_status = "rejected" if status == "severe_rejected" else status
        rec = await self.records.save(
            "PARTICIPANT",
            {
                "giveaway_id": giveaway_id,
                "telegram_id": telegram_id,
                "name": name,
                "votes": 0,
                "moderation_reason": reason,
                "severe_moderation": status == "severe_rejected",
                "moderation_category": severe_category,
            },
            status=record_status,
        )
        await self.audit.log(
            "participant_severe_name_rejected" if status == "severe_rejected" else f"participant_{record_status}",
            telegram_id,
            giveaway_id=giveaway_id,
            details={
                "participant_id": rec.id,
                "reason": reason,
                "moderation_category": severe_category,
            },
        )
        return rec, status

    async def cancel_active_entries(self, telegram_id: int) -> list[str]:
        """Legacy compatibility hook; name moderation never cancels other entries."""
        return []

    async def decide_review(self, participant_id: str, reviewer_id: int, decision: str, reason: str = ""):
        """Single-winner review decision; first authorized reviewer wins."""
        if decision not in {"approved", "rejected"}:
            raise ValueError("decision must be approved or rejected")
        current = await self.records.get(participant_id)
        if current is None or current.data.get("review_decision_locked"):
            return None
        rec = await self.records.try_transition(
            participant_id,
            current.status,
            decision,
            data={
                "review_decision_locked": True,
                "reviewed_by": reviewer_id,
                "reviewed_at": __import__("time").time(),
                "reject_reason": reason if decision == "rejected" else "",
            },
        )
        if rec is None:
            return None
        await self.audit.log(
            "participant_manual_approve" if decision == "approved" else "participant_manual_reject",
            reviewer_id,
            giveaway_id=rec.data.get("giveaway_id"),
            details={"participant_id": participant_id, "reason": reason if decision == "rejected" else ""},
        )
        return rec

    async def approve(self, participant_id: str, reviewer_id: int):
        current = await self.records.get(participant_id)
        if current is None:
            return None

        rec = await self.records.update(participant_id, status="approved")
        await self.audit.log(
            "participant_manual_approve", reviewer_id,
            giveaway_id=rec.data.get("giveaway_id") if rec else None,
            details={"participant_id": participant_id},
        )
        return rec

    async def reject(self, participant_id: str, reviewer_id: int, reason: str = ""):
        rec = await self.records.update(participant_id, status="rejected", data={"reject_reason": reason})
        await self.audit.log(
            "participant_manual_reject", reviewer_id,
            giveaway_id=rec.data.get("giveaway_id") if rec else None,
            details={"participant_id": participant_id, "reason": reason},
        )
        return rec

    async def list_for_giveaway(self, giveaway_id: str, status: str | None = None):
        results = await self.records.find("PARTICIPANT", giveaway_id=giveaway_id)
        if status:
            results = [r for r in results if r.status == status]
        return results

    async def find_by_telegram_id(self, giveaway_id: str, telegram_id: int):
        """Looks up a participant's current live (approved or
        pending_review) entry in one giveaway by their Telegram user id —
        used by the host-facing 🚫 Disqualify / ♻️ Undisqualify flow,
        which asks for a user id rather than an internal participant_id."""
        return await self.get_active_entry(giveaway_id, telegram_id)

    async def disqualify(self, participant_id: str, host_id: int):
        """Marks a participant as disqualified (e.g. caught cheating in
        the giveaway). Their entry stays 'approved' — status still means
        'went through moderation' — but the 'disqualified' data flag is
        what vote_service, winner_service and leaderboard now check to
        exclude them from further voting, winning, and ranking. Votes
        already recorded are left untouched (an audit trail of exactly
        what happened), only new votes are blocked."""
        rec = await self.records.update(participant_id, data={"disqualified": True})
        await self.audit.log(
            "participant_disqualified", host_id,
            giveaway_id=rec.data.get("giveaway_id") if rec else None,
            details={"participant_id": participant_id},
        )
        return rec

    async def undisqualify(self, participant_id: str, host_id: int):
        """Reverses disqualify() — restores normal voting/winning
        eligibility and the participant's normal (non-struck-through)
        channel card."""
        rec = await self.records.update(participant_id, data={"disqualified": False})
        await self.audit.log(
            "participant_undisqualified", host_id,
            giveaway_id=rec.data.get("giveaway_id") if rec else None,
            details={"participant_id": participant_id},
        )
        return rec
