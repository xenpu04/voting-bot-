"""
services/premium_service.py
Premium plans, activation, renewal (add-to-existing-expiry), expiry
monitoring, manual owner grant/revoke (spec 37-38, 48-57, 62).
"""
from __future__ import annotations
import logging
import time
from storage.record_manager import RecordManager
from services.audit_service import AuditService

DAY_SECONDS = 86400


class PremiumService:
    def __init__(self, records: RecordManager, audit: AuditService, creator_sync=None):
        self.records = records
        self.audit = audit
        self.creator_sync = creator_sync

    async def _sync_creator_access(self, user_id: int, expires_at: float | None) -> None:
        """Keep Mini App Premium gates aligned with the Bot's canonical entitlement."""
        if self.creator_sync is None:
            return
        first_name, username = "Telegram user", None
        try:
            profile = await self.records.find_one("BOT_USER", user_id=int(user_id))
            if profile is not None:
                first_name = str(profile.data.get("first_name") or first_name)
                username = profile.data.get("username")
        except Exception:
            logging.getLogger("premium_service").warning(
                "Could not read Telegram profile for Premium projection (user %s).", user_id
            )
        try:
            await self.creator_sync.enqueue_premium_access(
                int(user_id), expires_at, first_name=first_name, username=username
            )
        except Exception:
            # Premium activation is authoritative in Bot storage. The durable
            # Creator outbox is a projection and must not roll back the grant.
            logging.getLogger("premium_service").exception(
                "Could not queue Creator Premium projection for user %s.", user_id
            )

    async def sync_all_accounts_to_creator(self) -> int:
        """Reconcile existing Bot Premium records into the Mini App on startup."""
        if self.creator_sync is None:
            return 0
        accounts = await self.records.list("PREMIUM_ACCOUNT")
        now = time.time()
        synced = 0
        for account in accounts:
            try:
                user_id = int(account.data.get("user_id", 0))
            except (TypeError, ValueError):
                continue
            if user_id <= 0:
                continue
            expiry = account.data.get("expires_at", 0)
            await self._sync_creator_access(user_id, expiry if expiry > now else None)
            synced += 1
        return synced

    async def sync_all_accounts_to_creator(self) -> int:
        """Reconcile existing Bot Premium records into the Mini App on startup."""
        if self.creator_sync is None:
            return 0
        accounts = await self.records.list("PREMIUM_ACCOUNT")
        now = time.time()
        synced = 0
        for account in accounts:
            try:
                user_id = int(account.data.get("user_id", 0))
            except (TypeError, ValueError):
                continue
            if user_id <= 0:
                continue
            expiry = account.data.get("expires_at", 0)
            await self._sync_creator_access(user_id, expiry if expiry > now else None)
            synced += 1
        return synced

    # ---------------- Plans ----------------
    async def create_plan(self, actor_id: int, plan_id: str, name: str, duration_days: int,
                           price_inr: int, description: str = "", features: list[str] | None = None):
        rec = await self.records.save(
            "PREMIUM_PLAN",
            {
                "plan_id": plan_id,
                "name": name,
                "duration_days": duration_days,
                "price_inr": price_inr,
                "description": description,
                "features": features or [],
                "active": True,
            },
        )
        await self.audit.log("premium_plan_created", actor_id, details={"plan_id": plan_id})
        return rec

    async def list_active_plans(self):
        plans = await self.records.list("PREMIUM_PLAN")
        return [p for p in plans if p.data.get("active")]

    async def list_all_plans(self):
        """Every plan ever created, active or removed — used by
        /admin plan list so the owner can see (and target for removal)
        plans that no longer show up in /plans."""
        return await self.records.list("PREMIUM_PLAN")

    async def get_plan(self, plan_id: str):
        return await self.records.find_one("PREMIUM_PLAN", plan_id=plan_id)

    async def set_plan_active(self, actor_id: int, plan_record_id: str, active: bool):
        rec = await self.records.update(plan_record_id, data={"active": active})
        await self.audit.log("premium_plan_toggled", actor_id, details={"plan_record_id": plan_record_id, "active": active})
        return rec

    async def remove_plan(self, actor_id: int, plan_id: str):
        """Removes a plan by its human plan_id (spec: /admin needs a way to
        both add AND remove Premium plans). This is a soft-remove — the
        plan flips to active=False and simply stops appearing in
        list_active_plans()/(/plans) — never a hard delete, so any
        PREMIUM_ACCOUNT/PREMIUM_PAYMENT record that already references
        this plan_id keeps working and audit history stays intact.
        Returns the updated plan record, or None if no plan with that
        plan_id exists."""
        plan = await self.get_plan(plan_id)
        if plan is None:
            return None
        return await self.set_plan_active(actor_id, plan.id, False)

    # ---------------- Account status ----------------
    async def get_account(self, user_id: int):
        return await self.records.find_one("PREMIUM_ACCOUNT", user_id=user_id)

    async def is_active(self, user_id: int) -> bool:
        acc = await self.get_account(user_id)
        if acc is None:
            return False
        return acc.data.get("expires_at", 0) > time.time()

    async def activate_or_extend(self, user_id: int, actor_id: int, duration_days: int,
                                  source: str, plan_id: str | None = None):
        """
        Spec 48-49: fresh activation starts now; existing active premium
        extends from current expiry (never loses remaining time).
        """
        acc = await self.get_account(user_id)
        now = time.time()
        added_seconds = duration_days * DAY_SECONDS

        if acc is None:
            new_expiry = now + added_seconds
            rec, created = await self.records.save_if_unique(
                "PREMIUM_ACCOUNT", {"user_id": user_id},
                {"user_id": user_id, "started_at": now, "expires_at": new_expiry, "plan_id": plan_id},
            )
            if not created:
                # Lost the race: another concurrent activation already
                # created the account moments ago. Fall through to the
                # extend path below against what actually exists now,
                # rather than silently leaving a second orphaned record.
                acc = rec
                previous_expiry = acc.data.get("expires_at", now)
                base = previous_expiry if previous_expiry > now else now
                new_expiry = base + added_seconds
                updated = await self.records.update(
                    acc.id, data={"expires_at": new_expiry, "plan_id": plan_id}, status="active",
                )
                rec = updated or acc
                event = "premium_renewed" if previous_expiry > now else "premium_activated"
            else:
                event = "premium_activated"
                previous_expiry = None
        else:
            previous_expiry = acc.data.get("expires_at", now)
            base = previous_expiry if previous_expiry > now else now
            new_expiry = base + added_seconds
            # BUG FIX: must also reset status back to "active" here, not
            # just bump expires_at. check_and_expire_all() flips status to
            # "expired" once an account lapses, and update_record() leaves
            # status untouched unless explicitly passed. Without this, a
            # host who lets Premium lapse and then renews keeps a
            # permanently-stuck status="expired" record: is_active() still
            # reads correctly off expires_at so access itself isn't
            # affected, but accounts_needing_expiry_warning() (which
            # filters on status="active") would silently stop sending
            # 7/3/1-day warnings for that user forever, and
            # check_and_expire_all()'s `status != "expired"` guard would
            # never fire again on their NEXT expiry either — so a renewed
            # user's second expiry would go completely unnotified.
            updated = await self.records.update(
                acc.id, data={"expires_at": new_expiry, "plan_id": plan_id, "warned_thresholds": []},
                status="active",
            )
            if updated is None:
                # Defensive: the account record vanished between read and
                # write (should not happen under the single-process lock,
                # but never silently proceed with a stale reference).
                raise RuntimeError(f"Premium account record {acc.id} disappeared during update")
            rec = updated
            event = "premium_renewed" if previous_expiry > now else "premium_activated"

        await self.audit.log(
            event, actor_id, details={
                "user_id": user_id, "duration_days": duration_days, "source": source,
                "previous_expiry": previous_expiry, "new_expiry": new_expiry,
            },
        )
        await self._sync_creator_access(user_id, new_expiry)
        return rec, previous_expiry, new_expiry

    async def revoke(self, user_id: int, actor_id: int, reason: str = ""):
        acc = await self.get_account(user_id)
        if acc is None:
            return None
        rec = await self.records.update(acc.id, data={"expires_at": time.time()})
        await self.audit.log("premium_revoked", actor_id, details={"user_id": user_id, "reason": reason})
        await self._sync_creator_access(user_id, None)
        return rec

    async def check_and_expire_all(self):
        """Called by background task (spec 51)."""
        accounts = await self.records.list("PREMIUM_ACCOUNT")
        now = time.time()
        newly_expired = []
        for acc in accounts:
            if acc.data.get("expires_at", 0) <= now and acc.status != "expired":
                await self.records.update(acc.id, status="expired")
                newly_expired.append(acc)
                await self._sync_creator_access(int(acc.data.get("user_id", 0)), None)
        return newly_expired

    async def accounts_needing_expiry_warning(self, thresholds_days: tuple[int, ...] = (7, 3, 1)):
        """
        Spec 52: warn at 7/3/1 days before expiry, avoiding spam and avoiding
        outdated warnings if the user already renewed. Returns a list of
        (account, threshold_to_send, thresholds_to_mark_covered) tuples.

        If multiple thresholds have already been crossed by the time a sweep
        runs (e.g. a short-duration plan, or the job was down for a while),
        we send only the single most urgent/accurate one — but mark ALL
        crossed thresholds as covered, so a stale "7 days left" notice never
        goes out after we've already told the user "1 day left".
        """
        accounts = await self.records.list("PREMIUM_ACCOUNT", status="active")
        now = time.time()
        due = []
        for acc in accounts:
            expires_at = acc.data.get("expires_at", 0)
            if expires_at <= now:
                continue
            remaining_days = (expires_at - now) / DAY_SECONDS
            already_warned = set(acc.data.get("warned_thresholds", []))
            crossed = sorted(t for t in thresholds_days if remaining_days <= t)
            uncovered = [t for t in crossed if t not in already_warned]
            if uncovered:
                most_urgent = uncovered[0]  # smallest = most urgent/accurate
                due.append((acc, most_urgent, crossed))
        return due

    async def mark_warned(self, account_record_id: str, thresholds_covered: list[int] | int):
        acc = await self.records.get(account_record_id)
        if acc is None:
            return
        if isinstance(thresholds_covered, int):
            thresholds_covered = [thresholds_covered]
        warned = list(set(acc.data.get("warned_thresholds", [])) | set(thresholds_covered))
        await self.records.update(account_record_id, data={"warned_thresholds": warned})
