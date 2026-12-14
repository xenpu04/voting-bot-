"""Persistent, non-cash community rewards for ZEVIX users.

Credits are earned through participation, are not transferable, cannot be
purchased, have no cash value, and only fund an Owner-reviewed Premium-time
request. Every reward is idempotent through a unique event_key.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from config import CONFIG
from storage.record_manager import RecordManager

DAILY_REWARD = 10
REFERRAL_REWARD = 25
MISSION_REWARDS = {
    "first_entry": (20, "First approved giveaway entry"),
    "first_vote": (10, "First valid vote"),
    "first_giveaway": (30, "First giveaway created"),
    "connect_channel": (20, "First channel connected"),
}
CREDITS_PER_PREMIUM_DAY = 100
MAX_PREMIUM_REQUEST_DAYS = 30


class CommunityService:
    def __init__(self, records: RecordManager, audit=None, timezone_name: str | None = None):
        self.records = records
        self.audit = audit
        try:
            self.timezone = ZoneInfo(timezone_name or CONFIG.display_timezone or "Asia/Kolkata")
        except Exception:
            self.timezone = ZoneInfo("Asia/Kolkata")
        self._lock = asyncio.Lock()
        self._settings_lock = asyncio.Lock()

    def _today(self) -> str:
        return datetime.now(self.timezone).date().isoformat()

    @staticmethod
    def _default_reward_settings() -> dict:
        return {
            "daily_reward": DAILY_REWARD,
            "daily_enabled": True,
            "referral_reward": REFERRAL_REWARD,
            "referral_enabled": True,
            "premium_credits_per_day": CREDITS_PER_PREMIUM_DAY,
            "premium_max_days": MAX_PREMIUM_REQUEST_DAYS,
            "missions": {
                key: {"reward": reward, "label": label, "enabled": True}
                for key, (reward, label) in MISSION_REWARDS.items()
            },
        }

    async def _read_reward_settings(self) -> dict:
        """Read owner-managed settings; malformed values fall back safely."""
        record = await self.records.find_one("CONFIG", key="community_rewards")
        raw = record.data.get("settings", {}) if record else {}
        if not isinstance(raw, dict):
            raw = {}
        settings = self._default_reward_settings()

        def bounded(value, default, minimum=1, maximum=10000):
            try:
                return max(minimum, min(maximum, int(value)))
            except (TypeError, ValueError, OverflowError):
                return default

        def as_bool(value, default):
            if isinstance(value, bool):
                return value
            if isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in {"1", "true", "yes", "on"}:
                    return True
                if lowered in {"0", "false", "no", "off"}:
                    return False
            return default

        for key in ("daily_reward", "referral_reward"):
            settings[key] = bounded(raw.get(key, settings[key]), settings[key])
        for key in ("daily_enabled", "referral_enabled"):
            settings[key] = as_bool(raw.get(key, settings[key]), settings[key])
        settings["premium_credits_per_day"] = bounded(
            raw.get("premium_credits_per_day", settings["premium_credits_per_day"]),
            settings["premium_credits_per_day"], 1, 100000,
        )
        settings["premium_max_days"] = bounded(
            raw.get("premium_max_days", settings["premium_max_days"]),
            settings["premium_max_days"], 1, MAX_PREMIUM_REQUEST_DAYS,
        )
        raw_missions = raw.get("missions", {})
        if not isinstance(raw_missions, dict):
            raw_missions = {}
        for key, default in settings["missions"].items():
            item = raw_missions.get(key, {})
            if not isinstance(item, dict):
                item = {}
            label = item.get("label", default["label"])
            if not isinstance(label, str) or not 3 <= len(label.strip()) <= 80:
                label = default["label"]
            settings["missions"][key] = {
                "reward": bounded(item.get("reward", default["reward"]), default["reward"]),
                "label": label.strip(),
                "enabled": as_bool(item.get("enabled", True), True),
            }
        return settings

    async def get_reward_settings(self) -> dict:
        """Return a fresh copy of the persisted reward configuration."""
        async with self._settings_lock:
            return await self._read_reward_settings()

    async def set_reward_setting(
        self, setting: str, value, mission_key: str | None = None
    ) -> dict:
        """Validate and persist a single community-reward setting."""
        setting = str(setting or "").strip().lower()
        async with self._settings_lock:
            settings = await self._read_reward_settings()

            def bounded(raw, minimum=1, maximum=10000):
                try:
                    number = int(raw)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError("Enter a whole number.") from exc
                if not minimum <= number <= maximum:
                    raise ValueError(f"Choose a value between {minimum} and {maximum}.")
                return number

            def boolean(raw):
                lowered = str(raw).strip().lower()
                if lowered in {"on", "true", "yes", "1"}:
                    return True
                if lowered in {"off", "false", "no", "0"}:
                    return False
                raise ValueError("Use ON or OFF.")

            if setting in {"daily_reward", "referral_reward"}:
                settings[setting] = bounded(value)
            elif setting in {"daily_enabled", "referral_enabled"}:
                settings[setting] = boolean(value)
            elif setting == "premium_credits_per_day":
                settings[setting] = bounded(value, 1, 100000)
            elif setting == "premium_max_days":
                settings[setting] = bounded(value, 1, MAX_PREMIUM_REQUEST_DAYS)
            elif setting in {"mission_reward", "mission_enabled", "mission_label"}:
                key = str(mission_key or "").strip()
                if key not in settings["missions"]:
                    raise ValueError("Unknown mission key.")
                mission = settings["missions"][key]
                if setting == "mission_reward":
                    mission["reward"] = bounded(value)
                elif setting == "mission_enabled":
                    mission["enabled"] = boolean(value)
                else:
                    label = " ".join(str(value).split()).strip()
                    if not 3 <= len(label) <= 80:
                        raise ValueError("Mission label must be 3–80 characters.")
                    if any(ord(char) < 32 for char in label):
                        raise ValueError("Mission label contains control characters.")
                    mission["label"] = label
            else:
                raise ValueError("Unknown reward setting.")

            data = {"key": "community_rewards", "settings": settings}
            record = await self.records.find_one("CONFIG", key="community_rewards")
            if record is None:
                await self.records.save_if_unique(
                    "CONFIG", {"key": "community_rewards"}, data, status="active"
                )
            else:
                await self.records.update(record.id, data=data, status="active")
            return settings

    async def balance(self, user_id: int) -> int:
        rows = await self.records.find("CREDIT_TRANSACTION", user_id=int(user_id))
        return sum(int(row.data.get("amount", 0) or 0) for row in rows if row.status == "posted")

    async def _post_credit(self, user_id: int, amount: int, event_key: str, description: str,
                           metadata: dict | None = None) -> bool:
        if amount == 0 or not event_key:
            return False
        _, created = await self.records.save_if_unique(
            "CREDIT_TRANSACTION",
            unique_fields={"event_key": event_key},
            data={
                "user_id": int(user_id),
                "amount": int(amount),
                "event_key": event_key,
                "description": description[:120],
                "created_at": time.time(),
                "metadata": metadata or {},
            },
            status="posted",
        )
        if created and self.audit:
            await self.audit.log(
                "community_credit_earned" if amount > 0 else "community_credit_spent",
                int(user_id),
                details={"amount": int(amount), "event_key": event_key, "description": description[:80]},
            )
        return created

    async def claim_daily(self, user_id: int) -> tuple[bool, int, str]:
        async with self._lock:
            day = self._today()
            settings = await self.get_reward_settings()
            if not settings["daily_enabled"]:
                return False, await self.balance(user_id), day
            created = await self._post_credit(
                user_id, settings["daily_reward"], f"daily:{int(user_id)}:{day}",
                "Daily check-in reward", {"day": day, "reward": settings["daily_reward"]},
            )
            return created, await self.balance(user_id), day

    async def register_referral(self, referrer_id: int, referred_user_id: int) -> bool:
        settings = await self.get_reward_settings()
        if not settings["referral_enabled"]:
            return False
        referrer_id, referred_user_id = int(referrer_id), int(referred_user_id)
        if referrer_id <= 0 or referred_user_id <= 0 or referrer_id == referred_user_id:
            return False
        # Only accept referral links generated by an account that has started this bot.
        if await self.records.find_one("BOT_USER", user_id=referrer_id) is None:
            return False
        _, created = await self.records.save_if_unique(
            "REFERRAL",
            unique_fields={"referred_user_id": referred_user_id},
            data={
                "referrer_id": referrer_id,
                "referred_user_id": referred_user_id,
                "created_at": time.time(),
                "qualified_at": None,
                # Preserve the reward offered when this referral was created.
                "reward_amount": settings["referral_reward"],
            },
            status="pending",
        )
        return created

    async def qualify_referral(self, referred_user_id: int) -> bool:
        # Existing, already-attributed referrals remain valid when new
        # referral registration is paused. The ON/OFF switch prevents new
        # attributions; it does not retroactively erase an invite.
        settings = await self.get_reward_settings()
        referral = await self.records.find_one("REFERRAL", referred_user_id=int(referred_user_id))
        if referral is None:
            return False
        reward_amount = int(referral.data.get("reward_amount", settings["referral_reward"]))
        if referral.status == "pending":
            qualified = await self.records.try_transition(
                referral.id, "pending", "qualified",
                data={"qualified_at": time.time(), "reward_amount": reward_amount},
            )
            if qualified is None:
                # Another concurrent approval may have qualified it first.
                referral = await self.records.get(referral.id)
                if referral is None or referral.status != "qualified":
                    return False
                reward_amount = int(referral.data.get("reward_amount", reward_amount))
        elif referral.status != "qualified":
            return False
        # Idempotently finish a reward write if an earlier storage error
        # happened after the referral status transition. The amount was
        # recorded at attribution, so retries cannot change it.
        created = await self._post_credit(
            int(referral.data["referrer_id"]), reward_amount,
            f"referral:{int(referred_user_id)}",
            "Qualified referral reward",
            {"referred_user_id": int(referred_user_id), "reward": reward_amount},
        )
        return created

    async def _mission_eligible(self, user_id: int, mission_key: str) -> bool:
        user_id = int(user_id)
        if mission_key == "first_entry":
            rows = await self.records.find("PARTICIPANT", telegram_id=user_id)
            return any(row.status == "approved" for row in rows)
        if mission_key == "first_vote":
            rows = await self.records.find("VOTE", voter_id=user_id)
            return any(row.status == "valid" for row in rows)
        if mission_key == "first_giveaway":
            rows = await self.records.find("GIVEAWAY", host_id=user_id)
            return bool(rows)
        if mission_key == "connect_channel":
            rows = await self.records.find("CHANNEL", owner_id=user_id)
            return any(row.status == "active" for row in rows)
        return False

    async def mission_status(self, user_id: int) -> list[dict]:
        rows = await self.records.find("CREDIT_TRANSACTION", user_id=int(user_id))
        claimed = {str(row.data.get("event_key", "")) for row in rows if row.status == "posted"}
        settings = await self.get_reward_settings()
        result = []
        for key, mission in settings["missions"].items():
            result.append({
                "key": key,
                "label": mission["label"],
                "reward": mission["reward"],
                "enabled": mission["enabled"],
                "eligible": await self._mission_eligible(user_id, key),
                "claimed": f"mission:{int(user_id)}:{key}" in claimed,
            })
        return result

    async def claim_mission(self, user_id: int, mission_key: str) -> tuple[bool, str, int]:
        async with self._lock:
            settings = await self.get_reward_settings()
            mission = settings["missions"].get(mission_key)
            if mission is None:
                return False, "Unknown mission.", await self.balance(user_id)
            if not mission["enabled"]:
                return False, "This mission is currently unavailable.", await self.balance(user_id)
            reward, label = mission["reward"], mission["label"]
            event_key = f"mission:{int(user_id)}:{mission_key}"
            existing = await self.records.find_one("CREDIT_TRANSACTION", event_key=event_key)
            if existing is not None:
                return False, "This mission reward has already been claimed.", await self.balance(user_id)
            if not await self._mission_eligible(user_id, mission_key):
                return False, "Complete the mission first. Once verified, you can claim its reward.", await self.balance(user_id)
            created = await self._post_credit(user_id, reward, event_key, label)
            return created, ("Mission reward added." if created else "Already claimed."), await self.balance(user_id)

    async def referral_summary(self, user_id: int) -> dict:
        rows = await self.records.find("REFERRAL", referrer_id=int(user_id))
        return {
            "total": len(rows),
            "qualified": sum(1 for row in rows if row.status == "qualified"),
            "pending": sum(1 for row in rows if row.status == "pending"),
        }

    async def referral_leaderboard(self, limit: int = 10) -> list[dict]:
        rows = await self.records.list("REFERRAL", status="qualified")
        counts: dict[int, int] = {}
        for row in rows:
            uid = int(row.data.get("referrer_id", 0) or 0)
            if uid > 0:
                counts[uid] = counts.get(uid, 0) + 1
        ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:max(1, min(limit, 20))]
        result = []
        for user_id, count in ranked:
            user = await self.records.find_one("BOT_USER", user_id=user_id)
            data = user.data if user else {}
            name = " ".join(part for part in (data.get("first_name"), data.get("last_name")) if part).strip()
            result.append({"user_id": user_id, "name": name or (f"@{data['username']}" if data.get("username") else f"User {str(user_id)[-4:]}"), "count": count})
        return result

    async def credit_history(self, user_id: int, limit: int = 12) -> list:
        rows = await self.records.find("CREDIT_TRANSACTION", user_id=int(user_id))
        return sorted(rows, key=lambda row: float(row.data.get("created_at", row.created_at) or 0), reverse=True)[:max(1, min(limit, 30))]

    async def create_premium_request(self, user_id: int, days: int) -> tuple[bool, str, object | None]:
        days = int(days)
        settings = await self.get_reward_settings()
        max_days = settings["premium_max_days"]
        credits_per_day = settings["premium_credits_per_day"]
        if not 1 <= days <= max_days:
            return False, f"Choose between 1 and {max_days} days.", None
        async with self._lock:
            pending = [
                row for row in await self.records.list("PREMIUM_CREDIT_REQUEST", status="pending")
                if int(row.data.get("user_id", 0)) == int(user_id)
            ]
            if pending:
                return False, "You already have a request awaiting Owner review.", pending[0]
            needed = days * credits_per_day
            available = await self.balance(user_id)
            if available < needed:
                return False, f"You need {needed} credits; your current balance is {available}.", None
            import uuid
            request_key = uuid.uuid4().hex
            rec = await self.records.save(
                "PREMIUM_CREDIT_REQUEST",
                {
                    "request_key": request_key,
                    "user_id": int(user_id),
                    "days": days,
                    "credits": needed,
                    "created_at": time.time(),
                },
                status="pending",
            )
            return True, "Request sent to the Owner. Credits are not deducted until approval.", rec

    async def pending_premium_requests(self, limit: int = 30) -> list:
        rows = await self.records.list("PREMIUM_CREDIT_REQUEST", status="pending")
        return sorted(rows, key=lambda row: row.created_at)[:max(1, min(limit, 100))]

    async def process_premium_request(self, request_id: str, owner_id: int, approve: bool,
                                     premium_service) -> tuple[bool, str]:
        if int(owner_id) != int(CONFIG.owner_id):
            return False, "Only the main Owner can process these requests."
        async with self._lock:
            request = await self.records.get(request_id)
            if request is None or request.type != "PREMIUM_CREDIT_REQUEST":
                return False, "Request not found."
            if request.status != "pending":
                return False, "This request already has a final decision."
            if not approve:
                rejected = await self.records.try_transition(
                    request.id, "pending", "rejected",
                    data={"reviewed_by": int(owner_id), "reviewed_at": time.time()},
                )
                return (rejected is not None, "Request rejected." if rejected else "Request already processed.")

            user_id = int(request.data["user_id"])
            days = int(request.data["days"])
            credits = int(request.data["credits"])
            if await self.balance(user_id) < credits:
                await self.records.try_transition(
                    request.id, "pending", "rejected",
                    data={"reviewed_by": int(owner_id), "reviewed_at": time.time(), "decision_note": "Insufficient credits at approval time"},
                )
                return False, "Insufficient credits; request was closed without activating Premium."

            processing = await self.records.try_transition(
                request.id, "pending", "processing",
                data={"reviewed_by": int(owner_id), "reviewed_at": time.time()},
            )
            if processing is None:
                return False, "This request is already being processed."
            try:
                await premium_service.activate_or_extend(
                    user_id=user_id,
                    actor_id=int(owner_id),
                    duration_days=days,
                    source="earned_credits",
                    plan_id="COMMUNITY_CREDIT",
                )
                await self._post_credit(
                    user_id, -credits, f"premium-request:{request.id}",
                    f"Owner-approved Premium time: {days} day(s)",
                    {"request_id": request.id, "days": days},
                )
                await self.records.update(
                    request.id, status="approved",
                    data={"processed_at": time.time(), "credits_debited": credits},
                )
                return True, f"Approved. {days} Premium day(s) activated and {credits} credits debited."
            except Exception:
                # Keep an explicit failed state for owner audit; never retry an
                # uncertain activation blindly and risk double-granting time.
                await self.records.update(
                    request.id, status="failed",
                    data={"processed_at": time.time(), "decision_note": "Activation encountered an internal error; inspect Premium account and audit history."},
                )
                raise
