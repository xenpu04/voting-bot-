"""
services/vote_service.py
Implements per-giveaway voting rules, self-vote protection, atomic duplicate
prevention, host add/remove vote, undo, and membership-driven vote
deduction/restoration. The host chooses multi-vote ON/OFF at campaign setup.
"""
from __future__ import annotations
import asyncio
import logging
from contextlib import asynccontextmanager
from storage.record_manager import RecordManager
from services.audit_service import AuditService


class VoteError(Exception):
    pass


class VoteService:
    def __init__(self, records: RecordManager, audit: AuditService):
        self.records = records
        self.audit = audit

        self._membership_locks: dict[tuple[str, int], tuple[asyncio.Lock, int]] = {}

    @asynccontextmanager
    async def membership_reconcile_lock(self, giveaway_id: str, voter_id: int):
        """Serialize membership checks for one voter/campaign without leaking locks."""
        key = (str(giveaway_id), int(voter_id))
        entry = self._membership_locks.get(key)
        if entry is None:
            lock, users = asyncio.Lock(), 0
        else:
            lock, users = entry
        self._membership_locks[key] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            current = self._membership_locks.get(key)
            if current is not None and current[0] is lock:
                remaining = current[1] - 1
                if remaining <= 0:
                    self._membership_locks.pop(key, None)
                else:
                    self._membership_locks[key] = (lock, remaining)

    # ------------------------------------------------------------------
    # Normal voting
    # ------------------------------------------------------------------
    async def multi_vote_enabled(self, giveaway_id: str) -> bool:
        """Return the immutable vote mode stored on the giveaway.

        ON: one vote per Telegram account per contestant.
        OFF: one total vote per Telegram account in that giveaway.
        Legacy campaigns without the field default to ON to preserve their
        previous one-vote-per-contestant behaviour.
        """
        giveaway = await self.records.get(giveaway_id)
        return True if giveaway is None else bool(giveaway.data.get("multi_vote_enabled", True))

    async def self_voting_enabled(self, giveaway_id: str) -> bool:
        """New campaigns opt in; legacy campaigns retain the previous block."""
        giveaway = await self.records.get(giveaway_id)
        return bool(giveaway and giveaway.data.get("allow_self_vote", False))

    async def has_voted(self, giveaway_id: str, participant_id: str, voter_id: int) -> bool:
        multi_enabled = await self.multi_vote_enabled(giveaway_id)
        scope = (
            {"giveaway_id": giveaway_id, "participant_id": participant_id, "voter_id": voter_id}
            if multi_enabled
            else {"giveaway_id": giveaway_id, "voter_id": voter_id}
        )
        existing = await self.records.find_one("VOTE", **scope)
        # A membership deduction removes the vote from the visible tally,
        # but it does not refund the account's one-vote slot. The unique
        # VOTE record remains the durable proof that this account already
        # cast within the configured scope.
        return existing is not None and existing.status in {"valid", "deducted"}

    async def _get_scoped_participant(self, giveaway_id: str, participant_id: str):
        """Loophole close: callback_data (and /addvote's typed participant_id)
        both carry a giveaway_id and a participant_id as two SEPARATE, unlinked
        values. Without this check, nothing stops a forged callback_query — or
        a host running /addvote with a participant_id copied from someone
        else's giveaway — from crediting votes to a participant who doesn't
        actually belong to that giveaway, or who was never approved. Every
        vote mutation must go through here rather than trusting the pair as
        given."""
        participant = await self.records.get(participant_id)
        if participant is None or participant.type != "PARTICIPANT":
            return None
        if participant.data.get("giveaway_id") != giveaway_id:
            return None
        return participant

    async def cast_vote(
        self,
        giveaway_id: str,
        participant_id: str,
        voter_id: int,
        voter_name: str | None = None,
        voter_username: str | None = None,
    ):
        """
        Enforce the host-selected rule stored on this giveaway. Multi ON
        permits one vote per contestant per Telegram account; Multi OFF
        permits one total vote per Telegram account in this giveaway.
        Self-voting is governed independently by the giveaway's immutable
        allow_self_vote setting (legacy campaigns default to disabled).

        Multi OFF uses one atomic storage transaction to create or move the
        voter's single active vote and update the affected contestant totals.
        Multi ON retains the atomic find-or-create rule per contestant. The
        Telegram Bot's saved giveaway record remains authoritative.
        """
        participant = await self._get_scoped_participant(giveaway_id, participant_id)
        if participant is None:
            raise VoteError("invalid_participant")
        if participant.status != "approved":
            # Blocks voting for a still-pending or already-rejected entry —
            # a forged/replayed callback pointing at one of those must not
            # count, even if the giveaway_id/participant_id pair is real.
            raise VoteError("not_approved")
        if participant.data.get("disqualified"):
            # Host caught this contestant cheating and disqualified them
            # via the dashboard — their channel button is already swapped
            # to a non-voting one, but this is the actual enforcement in
            # case of a forged/replayed callback_query.
            raise VoteError("disqualified")
        if (
            participant.data.get("telegram_id") == voter_id
            and not await self.self_voting_enabled(giveaway_id)
        ):
            raise VoteError("self_vote")

        multi_enabled = await self.multi_vote_enabled(giveaway_id)
        vote_data = {
            "giveaway_id": giveaway_id,
            "participant_id": participant_id,
            "voter_id": voter_id,
            "multi_vote_enabled": multi_enabled,
            "kind": "NORMAL",
            # Captured at cast time for the owner-only voter lookup screen.
            "voter_name": (voter_name or "").strip(),
            "voter_username": (voter_username or "").strip(),
        }

        if not multi_enabled:
            # Multi OFF is one active vote total. A vote for a different
            # contestant moves the existing vote instead of rejecting the
            # voter; storage adjusts both contestant counters atomically.
            vote, outcome, previous_participant_id = await self.records.cast_or_switch_single_vote(
                giveaway_id, participant_id, voter_id, vote_data
            )
            if outcome == "invalid_participant":
                raise VoteError("invalid_participant")
            if outcome in {"duplicate", "conflict"} or vote is None:
                raise VoteError("already_voted")

            if outcome == "created":
                await self.audit.log(
                    "vote_cast", voter_id, giveaway_id=giveaway_id,
                    details={"participant_id": participant_id, "vote_id": vote.id},
                )
            elif outcome == "switched":
                await self.audit.log(
                    "vote_switched", voter_id, giveaway_id=giveaway_id,
                    details={
                        "from_participant_id": previous_participant_id,
                        "to_participant_id": participant_id,
                        "vote_id": vote.id,
                    },
                )
            elif outcome == "restored":
                await self.audit.log(
                    "vote_restored", voter_id, giveaway_id=giveaway_id,
                    details={
                        "participant_id": participant_id,
                        "vote_id": vote.id,
                        "reason": "confirmed_vote_after_membership_deduction",
                    },
                )
            return vote

        # Multi ON retains its existing rule: one vote per contestant per account.
        unique_fields = {
            "giveaway_id": giveaway_id,
            "participant_id": participant_id,
            "voter_id": voter_id,
        }
        vote, created = await self.records.save_if_unique(
            "VOTE",
            unique_fields=unique_fields,
            data=vote_data,
            status="valid",
        )
        if not created:
            raise VoteError("already_voted")

        await self._bump_participant_votes(participant_id, +1)
        await self.audit.log(
            "vote_cast", voter_id, giveaway_id=giveaway_id,
            details={"participant_id": participant_id, "vote_id": vote.id},
        )
        return vote

    # ------------------------------------------------------------------
    # Host manual votes (spec 24-26)
    # ------------------------------------------------------------------
    async def add_manual_vote(self, giveaway_id: str, participant_id: str, host_id: int, amount: int):
        if amount <= 0:
            raise VoteError("invalid_amount")
        if await self._get_scoped_participant(giveaway_id, participant_id) is None:
            raise VoteError("invalid_participant")
        vote = await self.records.save(
            "MANUAL_VOTE",
            {
                "giveaway_id": giveaway_id,
                "participant_id": participant_id,
                "host_id": host_id,
                "amount": amount,
                "direction": "ADD",
            },
            status="valid",
        )
        await self._bump_participant_votes(participant_id, amount)
        await self.audit.log(
            "manual_vote_add", host_id, giveaway_id=giveaway_id,
            details={"participant_id": participant_id, "amount": amount, "vote_id": vote.id},
        )
        return vote

    async def remove_manual_vote(self, giveaway_id: str, participant_id: str, host_id: int, amount: int):
        if amount <= 0:
            raise VoteError("invalid_amount")
        if await self._get_scoped_participant(giveaway_id, participant_id) is None:
            raise VoteError("invalid_participant")
        vote = await self.records.save(
            "MANUAL_VOTE",
            {
                "giveaway_id": giveaway_id,
                "participant_id": participant_id,
                "host_id": host_id,
                "amount": amount,
                "direction": "REMOVE",
            },
            status="valid",
        )
        await self._bump_participant_votes(participant_id, -amount)
        await self.audit.log(
            "manual_vote_remove", host_id, giveaway_id=giveaway_id,
            details={"participant_id": participant_id, "amount": amount, "vote_id": vote.id},
        )
        return vote

    async def undo_last_manual_action(self, giveaway_id: str, host_id: int):
        """Undo the most recent MANUAL_VOTE by this host for this giveaway.

        Returns (undo_rec, participant_id) — callers need participant_id
        to refresh that contestant's live vote-count button in the
        channel (undoing a manual vote changes the total just like the
        original add/remove did, so the channel card must be re-synced
        the same way)."""
        manual_votes = await self.records.find("MANUAL_VOTE", giveaway_id=giveaway_id, host_id=host_id)
        if not manual_votes:
            raise VoteError("nothing_to_undo")
        last = sorted(manual_votes, key=lambda r: r.created_at)[-1]
        if last.data.get("undone"):
            raise VoteError("already_undone")

        participant_id = last.data["participant_id"]
        reverse_amount = -last.data["amount"] if last.data["direction"] == "ADD" else last.data["amount"]
        await self._bump_participant_votes(participant_id, reverse_amount)
        await self.records.update(last.id, data={"undone": True})
        undo_rec = await self.records.save(
            "AUDIT",
            {
                "action": "undo_event",
                "actor_id": host_id,
                "giveaway_id": giveaway_id,
                "details": {"reverted_vote_id": last.id, "amount": reverse_amount},
            },
        )
        return undo_rec, participant_id

    # ------------------------------------------------------------------
    # Membership-driven deduction / restoration (spec 29-30)
    # ------------------------------------------------------------------
    async def deduct_for_membership_leave(self, giveaway_id: str, voter_id: int, participant_id: str):
        vote = await self.records.find_one(
            "VOTE", giveaway_id=giveaway_id, participant_id=participant_id, voter_id=voter_id
        )
        if not vote:
            return None
        changed, _participant = await self.records.try_transition_and_adjust_votes(
            vote.id,
            expected_status="valid",
            new_status="deducted",
            participant_id=participant_id,
            votes_delta=-1,
            data={"deduction_reason": "left_required_channel"},
        )
        if changed is None:
            return None
        try:
            await self.audit.log(
                "vote_deducted", voter_id, giveaway_id=giveaway_id,
                details={"participant_id": participant_id, "vote_id": changed.id},
            )
        except Exception:
            logging.getLogger("votes").exception("Could not append vote-deduction audit event")
        return changed

    async def restore_after_membership_rejoin(self, giveaway_id: str, voter_id: int, participant_id: str):
        vote = await self.records.find_one(
            "VOTE", giveaway_id=giveaway_id, participant_id=participant_id, voter_id=voter_id
        )
        if not vote:
            return None
        changed, _participant = await self.records.try_transition_and_adjust_votes(
            vote.id,
            expected_status="deducted",
            new_status="valid",
            participant_id=participant_id,
            votes_delta=+1,
            data={"restored": True},
        )
        if changed is None:
            return None
        try:
            await self.audit.log(
                "vote_restored", voter_id, giveaway_id=giveaway_id,
                details={"participant_id": participant_id, "vote_id": changed.id},
            )
        except Exception:
            logging.getLogger("votes").exception("Could not append vote-restoration audit event")
        return changed

    # ------------------------------------------------------------------
    async def _bump_participant_votes(self, participant_id: str, delta: int):
        # Vote increments can arrive concurrently from public votes and host
        # adjustments. Keep the read/modify/write inside the storage lock so
        # one update can never overwrite another.
        return await self.records.adjust_participant_votes(participant_id, delta)
