"""
services/participant_service.py
Participant registration + moderation outcome handling (spec 14, 20, 21).
"""
from __future__ import annotations
import time
from storage.record_manager import RecordManager
from services.audit_service import AuditService
from services.moderation_pipeline import ModerationPipeline, ModerationOutcome


class ParticipantService:
    _RETRYABLE_MODERATION_REASONS = (
        "AI moderation not configured",
        "Name moderation capacity reached",
        "Groq moderation quota cooldown",
        "AI request timed out",
        "AI request failed",
        "All API keys temporarily unavailable",
    )

    @classmethod
    def _is_retryable_moderation_reason(cls, reason: str | None) -> bool:
        """Only provider/capacity failures are retried; policy ambiguity is not."""
        value = str(reason or "")
        return any(value.startswith(prefix) for prefix in cls._RETRYABLE_MODERATION_REASONS)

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
        # Every participant submission must pass through the AI-first
        # moderation pipeline. Deterministic local rules are evaluated inside
        # that pipeline as safety vetoes, never as an offline approval path.
        severe_category = None
        outcome, model_reason = await self.moderation.evaluate(moderation_input)
        retry_pending = (
            outcome == ModerationOutcome.MANUAL_REVIEW
            and self._is_retryable_moderation_reason(model_reason)
        )
        reason = "The display name did not meet the bot's naming rules."
        if outcome in (ModerationOutcome.SEVERE_REJECT, ModerationOutcome.PERMANENT_BAN):
            local_categories = {
                "Child-safety exploitation category",
                "Illegal drug-trade category",
                "Malicious cybercrime-promotion category",
                "High-risk prohibited-activity category",
            }
            severe_category = (
                str(model_reason)
                if str(model_reason or "") in local_categories
                else "High-confidence prohibited-activity category (AI moderation)"
            )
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
                reason = "This name needs an additional AI safety review."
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
                "moderation_detail": str(model_reason or reason)[:180],
                "moderation_retry_pending": bool(retry_pending),
                "moderation_retry_after": time.time() + 65 if retry_pending else 0,
                "moderation_retry_attempts": 0,
                # Persist the private identity context only when a retry is
                # needed; clear it as soon as a definitive verdict is reached.
                "moderation_retry_input": moderation_input if retry_pending else "",
                "moderation_review_notified_to": [],
                "moderation_review_notification_pending": status == "pending_review",
                "moderation_review_notify_after": time.time() + 300 if status == "pending_review" else 0,
                "moderation_review_notification_attempts": 0,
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

    async def retry_capacity_limited_reviews(self, now: float | None = None, limit: int = 2):
        """Re-check only entries held because the provider was temporarily unavailable.

        The status compare-and-swap means a human moderator's decision always
        wins if it happened before this background pass.
        Returns (updated_record, final_public_status) pairs for side effects.
        """
        current_time = time.time() if now is None else float(now)
        pending = await self.records.list("PARTICIPANT", status="pending_review")
        due = [
            record for record in pending
            if record.data.get("moderation_retry_pending")
            and float(record.data.get("moderation_retry_after", 0) or 0) <= current_time
            and str(record.data.get("moderation_retry_input") or "").strip()
        ]
        due.sort(key=lambda record: record.created_at)
        results = []

        for record in due[:max(1, min(int(limit), 5))]:
            attempts = int(record.data.get("moderation_retry_attempts", 0) or 0)
            retry_input = str(record.data.get("moderation_retry_input") or "")
            try:
                outcome, detail = await self.moderation.evaluate(retry_input)
            except Exception:
                outcome, detail = ModerationOutcome.MANUAL_REVIEW, "AI request failed"

            if outcome == ModerationOutcome.MANUAL_REVIEW:
                retryable = self._is_retryable_moderation_reason(detail)
                missing_configuration = str(detail or "").startswith("AI moderation not configured")
                # A missing provider key is a setup problem, not a final human
                # policy verdict. Keep the original submission available for
                # automatic re-check after the Owner configures the key.
                quota_or_setup_hold = (
                    missing_configuration
                    or str(detail or "").startswith("Name moderation capacity reached")
                    or str(detail or "").startswith("Groq moderation quota cooldown")
                    or str(detail or "").startswith("All API keys temporarily unavailable")
                )
                # Keep quota/setup holds queued until an AI verdict is actually
                # obtained. Only repeated transient transport failures exhaust
                # their retry budget and then escalate to the host/Owner.
                retry_again = retryable and (quota_or_setup_hold or attempts + 1 < 12)
                retry_delay = 300 if missing_configuration else 90
                updated = await self.records.update(
                    record.id,
                    data={
                        "moderation_detail": str(detail or "Name moderation requires review")[:180],
                        "moderation_retry_attempts": attempts + 1,
                        "moderation_retry_pending": retry_again,
                        "moderation_retry_after": current_time + retry_delay if retry_again else 0,
                        "moderation_retry_input": retry_input if retry_again else "",
                        # Legacy queued entries predate reviewer-delivery
                        # receipts. If they were waiting for an AI retry,
                        # ensure their Owner/host notification is also sent.
                        "moderation_review_notification_pending": bool(
                            record.data.get(
                                "moderation_review_notification_pending",
                                record.data.get("moderation_retry_pending", False),
                            )
                        ),
                        "moderation_review_notify_after": float(
                            record.data.get(
                                "moderation_review_notify_after",
                                current_time if record.data.get("moderation_retry_pending") else 0,
                            ) or 0
                        ),
                    },
                )
                if updated is not None and not retry_again and not missing_configuration:
                    # Once transient provider retries are exhausted, the case
                    # finally becomes a genuine human-review item. Return it
                    # once so the host and Owner receive the same controls.
                    results.append((updated, "manual_review"))
                continue

            severe = outcome in (ModerationOutcome.SEVERE_REJECT, ModerationOutcome.PERMANENT_BAN)
            if outcome == ModerationOutcome.APPROVE:
                new_status, public_status = "approved", "approved"
                action = "participant_moderation_auto_approved"
            elif severe:
                new_status, public_status = "rejected", "severe_rejected"
                action = "participant_moderation_auto_severe_rejected"
            else:
                new_status, public_status = "rejected", "rejected"
                action = "participant_moderation_auto_rejected"

            updated = await self.records.try_transition(
                record.id,
                "pending_review",
                new_status,
                data={
                    "moderation_retry_pending": False,
                    "moderation_retry_after": 0,
                    "moderation_retry_attempts": attempts + 1,
                    "moderation_retry_input": "",
                    "moderation_detail": str(detail or "")[:180],
                    "moderation_reason": (
                        "Name approved after automatic re-check."
                        if new_status == "approved"
                        else "This name contains language that is not allowed."
                    ),
                    "severe_moderation": bool(severe),
                    "moderation_category": (
                        "High-confidence prohibited-activity category (automatic re-check)"
                        if severe else None
                    ),
                    "moderation_auto_rechecked_at": current_time,
                    "moderation_review_notification_pending": False,
                    "moderation_review_notify_after": 0,
                },
            )
            if updated is None:
                continue
            await self.audit.log(
                action,
                int(record.data.get("telegram_id", 0) or 0),
                giveaway_id=record.data.get("giveaway_id"),
                details={
                    "participant_id": record.id,
                    "moderation_detail": str(detail or "")[:120],
                },
            )
            results.append((updated, public_status))

        return results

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
                "moderation_retry_pending": False,
                "moderation_retry_after": 0,
                "moderation_retry_input": "",
                "moderation_review_notification_pending": False,
                "moderation_review_notify_after": 0,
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

        rec = await self.records.update(
            participant_id,
            status="approved",
            data={
                "moderation_retry_pending": False,
                "moderation_retry_after": 0,
                "moderation_retry_input": "",
            },
        )
        await self.audit.log(
            "participant_manual_approve", reviewer_id,
            giveaway_id=rec.data.get("giveaway_id") if rec else None,
            details={"participant_id": participant_id},
        )
        return rec

    async def reject(self, participant_id: str, reviewer_id: int, reason: str = ""):
        rec = await self.records.update(
            participant_id,
            status="rejected",
            data={
                "reject_reason": reason,
                "moderation_retry_pending": False,
                "moderation_retry_after": 0,
                "moderation_retry_input": "",
            },
        )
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
