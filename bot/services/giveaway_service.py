"""
services/giveaway_service.py
Giveaway creation, configuration and lifecycle (spec sections 10-12, 32).
"""
from __future__ import annotations
import time
from typing import Any
from config import CONFIG
from storage.record_manager import RecordManager
from services.audit_service import AuditService


class ActiveGiveawayConflict(Exception):
    """A destination channel already has an active giveaway."""

    def __init__(self, giveaway_id: str):
        self.giveaway_id = str(giveaway_id)
        super().__init__(f"Channel already has active giveaway {self.giveaway_id}")


class HostChannelOwnershipConflict(Exception):
    """The selected hosting-channel owner does not match the giveaway host."""


class GiveawayService:
    def __init__(self, records: RecordManager, audit: AuditService):
        self.records = records
        self.audit = audit

    async def create_giveaway(self, host_id: int, channel_id: int, config: dict[str, Any]):
        """
        config keys (all optional unless noted, spec section 11):
        title* description prize start_time end_time min_votes max_winners
        required_channels[] review_chat_id moderation_settings voting_settings
        winner_rule('highest'|'random_tie'|'host_select')
        tie_rule('all'|'random'|'host')

        Note: there is deliberately no 'image_protection' option here —
        that was a participant-photo-submission feature, removed from the
        product entirely (see the deleted handlers/image_protection.py).
        """
        channel_owner_id = int(config.get("hosting_channel_owner_id") or host_id)
        if channel_owner_id != int(host_id):
            raise HostChannelOwnershipConflict(
                "The selected hosting channel belongs to a different host."
            )

        data = {
            "host_id": int(host_id),
            "channel_owner_id": channel_owner_id,
            "channel_id": channel_id,
            "hosting_channel_record_id": config.get("hosting_channel_record_id"),
            "title": config.get("title", "Untitled Giveaway"),
            "description": config.get("description", ""),
            "prize": config.get("prize", ""),
            "start_time": config.get("start_time", time.time()),
            "end_time": config.get("end_time"),
            "min_votes": config.get("min_votes", 0),
            "max_winners": config.get("max_winners", 1),
            # Force Join requirements are independent from channel_id, the
            # giveaway's publishing destination. Host-channel selection
            # never silently changes this list; it stays on the configured
            # default unless the host explicitly selects a separate Force Join channel.
            "required_channels": config.get("required_channels") or [CONFIG.required_channel],
            "review_chat_id": config.get("review_chat_id"),
            "moderation_settings": config.get("moderation_settings", {}),
            "voting_settings": config.get("voting_settings", {}),
            # Preserve the historical rule for existing campaigns. New hosts
            # explicitly choose ON/OFF in the creation flow.
            "multi_vote_enabled": bool(config.get("multi_vote_enabled", True)),
            # Explicit opt-in for new campaigns only; legacy records without
            # this field keep the original self-vote prohibition.
            "allow_self_vote": bool(config.get("allow_self_vote", False)),
            "winner_rule": config.get("winner_rule", "highest"),
            "tie_rule": config.get("tie_rule", "all"),
            "state": "ACTIVE",  # ACTIVE -> ENDED
            "announcement_status": "pending",
        }
        creation_key = str(config.get("creation_key") or "").strip()
        if creation_key:
            data["creation_key"] = creation_key

        # The storage lock makes the active-channel check and insert one
        # atomic operation. It also sees legacy active records that predate
        # this guard, and the creation key remains idempotent across retries.
        rec, created, channel_conflict = await self.records.save_giveaway_if_channel_available(
            data, status="ACTIVE"
        )
        if channel_conflict:
            raise ActiveGiveawayConflict(rec.id)
        if not created:
            return rec

        await self.audit.log("giveaway_created", host_id, giveaway_id=rec.id, details={"title": data["title"]})
        return rec

    async def mark_announcement_sending(self, giveaway_id: str):
        return await self.records.update(
            giveaway_id,
            data={"announcement_status": "sending", "announcement_attempted_at": time.time()},
        )

    async def mark_announcement_sent(self, giveaway_id: str, message_id: int):
        return await self.records.update(
            giveaway_id,
            data={
                "announcement_status": "sent",
                "announcement_message_id": int(message_id),
                "announcement_sent_at": time.time(),
                "announcement_error": None,
            },
        )

    async def mark_announcement_failed(self, giveaway_id: str, error: str):
        return await self.records.update(
            giveaway_id,
            data={
                "announcement_status": "failed",
                "announcement_error": str(error or "Telegram delivery failed")[:160],
                "announcement_failed_at": time.time(),
            },
        )

    async def get(self, giveaway_id: str):
        return await self.records.get(giveaway_id)

    async def is_host(self, giveaway_id: str, user_id: int) -> bool:
        rec = await self.records.get(giveaway_id)
        return bool(rec and rec.data.get("host_id") == user_id)

    async def update_config(self, giveaway_id: str, actor_id: int, **fields):
        rec = await self.records.update(giveaway_id, data=fields)
        await self.audit.log("giveaway_updated", actor_id, giveaway_id=giveaway_id, details=fields)
        return rec

    async def end_giveaway(self, giveaway_id: str, actor_id: int, reason: str):
        """
        Atomic ACTIVE -> ENDED transition (spec section 33: ending must be
        idempotent — a double-tapped "End" button, or two admins ending the
        same giveaway at once, must not run winner selection or announce
        winners twice). A plain read-then-write here would let both calls
        see state=="ACTIVE" and both proceed.

        Returns the updated record, or None if the giveaway was already
        ended (or never existed) — callers must treat None as "someone
        already handled this", not as an error, and must NOT re-run winner
        selection or re-announce in that case.
        """
        rec = await self.records.try_transition(
            giveaway_id, "ACTIVE", "ENDED",
            data={"ended_reason": reason, "state": "ENDED", "ended_at": time.time()},
        )
        if rec is None:
            return None
        await self.audit.log("giveaway_ended", actor_id, giveaway_id=giveaway_id, details={"reason": reason})
        return rec

    async def list_active(self):
        return await self.records.find("GIVEAWAY", state="ACTIVE")

    async def list_by_host(self, host_id: int):
        return await self.records.find("GIVEAWAY", host_id=host_id)

    async def list_active_by_host(self, host_id: int):
        """Return only campaigns that are still running for this host."""
        campaigns = await self.records.find("GIVEAWAY", host_id=int(host_id))
        active_states = {"ACTIVE", "RUNNING", "OPEN"}
        return [
            campaign for campaign in campaigns
            if str(campaign.status or "").upper() in active_states
            and str(campaign.data.get("state") or campaign.status or "").upper() in active_states
        ]

    async def active_host_channel_ownership_conflicts(self):
        """Audit active campaigns against the owner of their saved host-channel record.

        This is read-only. Missing or mismatched legacy links are reported so
        the Owner can resolve them without silently moving campaigns or votes.
        """
        conflicts = []
        for campaign in await self.list_active():
            host_id = int(campaign.data.get("host_id") or 0)
            channel_id = campaign.data.get("channel_id")
            record_id = campaign.data.get("hosting_channel_record_id")
            channel_record = await self.records.get(str(record_id)) if record_id else None
            channel_owner_id = None
            reason = None

            if channel_record is None:
                reason = "missing_hosting_channel_record"
            elif channel_record.type != "GIVEAWAY_HOST_CHANNEL" or channel_record.status != "active":
                reason = "invalid_hosting_channel_record"
            else:
                channel_owner_id = int(channel_record.data.get("owner_id") or 0)
                record_chat_id = channel_record.data.get("chat_id")
                if channel_owner_id != host_id:
                    reason = "host_owner_mismatch"
                elif str(record_chat_id).strip() != str(channel_id).strip():
                    reason = "hosting_channel_mismatch"
                else:
                    saved_owner_id = campaign.data.get("channel_owner_id")
                    if saved_owner_id not in (None, "") and int(saved_owner_id) != channel_owner_id:
                        reason = "owner_snapshot_mismatch"

            if reason:
                conflicts.append({
                    "giveaway_id": campaign.id,
                    "host_id": host_id,
                    "channel_id": channel_id,
                    "channel_record_id": str(record_id) if record_id else None,
                    "channel_owner_id": channel_owner_id,
                    "reason": reason,
                    "title": campaign.data.get("title") or "Giveaway",
                })
        return conflicts

    async def repair_missing_host_channel_links(
        self,
        actor_id: int,
        *,
        resolved_channel_ids: dict[str, int] | None = None,
        host_channel_service=None,
    ) -> dict[str, list[dict]]:
        """Safely normalize legacy @usernames and repair exact owner/channel links.

        Username references are normalized only from IDs returned by Telegram
        getChat during the explicit Owner repair command. A saved host-channel
        record is linked only when its owner and numeric chat ID match, and the
        live verifier confirms both the host and Bot still have required admin
        rights. No campaign is ended and no participant or vote is changed.
        """
        resolved_channel_ids = resolved_channel_ids or {}
        host_channels = await self.records.list("GIVEAWAY_HOST_CHANNEL", status="active")
        normalized: list[dict] = []
        repaired: list[dict] = []
        unresolved: list[dict] = []
        active = await self.list_active()
        campaigns = []

        # Convert resolvable legacy @username references to the exact Telegram
        # chat ID returned by getChat. This preserves the current destination
        # while preventing a later username change/reassignment from silently
        # redirecting an active campaign.
        for campaign in active:
            raw_channel_id = str(campaign.data.get("channel_id") or "").strip()
            resolved_id = resolved_channel_ids.get(raw_channel_id)
            if resolved_id is not None:
                try:
                    canonical_id = int(resolved_id)
                except (TypeError, ValueError):
                    canonical_id = 0
                if canonical_id and raw_channel_id != str(canonical_id):
                    updated = await self.records.update(
                        campaign.id,
                        data={"channel_id": canonical_id},
                    )
                    if updated is not None:
                        campaign = updated
                        normalized.append({
                            "giveaway_id": campaign.id,
                            "from": raw_channel_id,
                            "to": canonical_id,
                        })
                        await self.audit.log(
                            "legacy_giveaway_channel_reference_normalized",
                            int(actor_id),
                            giveaway_id=campaign.id,
                            details={
                                "previous_channel_reference": raw_channel_id,
                                "telegram_chat_id": canonical_id,
                            },
                        )
            campaigns.append(campaign)

        for campaign in campaigns:
            if campaign.data.get("hosting_channel_record_id"):
                continue

            host_id = int(campaign.data.get("host_id") or 0)
            channel_id = str(campaign.data.get("channel_id") or "").strip()
            if not host_id or not channel_id:
                unresolved.append({
                    "giveaway_id": campaign.id,
                    "reason": "missing_host_or_channel",
                    "matches": 0,
                })
                continue

            matches = []
            for record in host_channels:
                try:
                    record_owner = int(record.data.get("owner_id") or 0)
                except (TypeError, ValueError):
                    continue
                record_channel = str(record.data.get("chat_id") or "").strip()
                if record_owner == host_id and record_channel == channel_id:
                    matches.append(record)

            if len(matches) != 1:
                unresolved.append({
                    "giveaway_id": campaign.id,
                    "reason": "no_exact_match" if not matches else "ambiguous_exact_match",
                    "matches": len(matches),
                })
                continue

            channel_record = matches[0]
            if host_channel_service is not None:
                try:
                    await host_channel_service.verify_for_host(channel_record.id, host_id)
                except Exception:
                    unresolved.append({
                        "giveaway_id": campaign.id,
                        "reason": "live_host_or_bot_permissions_unverified",
                        "matches": 1,
                    })
                    continue

            updated = await self.records.update(
                campaign.id,
                data={
                    "hosting_channel_record_id": channel_record.id,
                    "channel_owner_id": host_id,
                },
            )
            if updated is None:
                unresolved.append({
                    "giveaway_id": campaign.id,
                    "reason": "campaign_disappeared",
                    "matches": 1,
                })
                continue

            repaired.append({
                "giveaway_id": campaign.id,
                "channel_record_id": channel_record.id,
                "channel_id": channel_id,
                "host_id": host_id,
            })
            await self.audit.log(
                "legacy_giveaway_host_channel_link_repaired",
                int(actor_id),
                giveaway_id=campaign.id,
                details={
                    "channel_record_id": channel_record.id,
                    "channel_id": channel_id,
                    "host_id": host_id,
                },
            )

        return {
            "normalized": normalized,
            "repaired": repaired,
            "unresolved": unresolved,
        }

    async def active_channel_conflicts(self):
        """Return channels with multiple active giveaways without mutating them.

        Existing campaigns are never automatically ended; the Owner can
        review the channel, hosts and giveaway IDs and decide what to keep.
        """
        by_channel: dict[str, list[Any]] = {}
        for giveaway in await self.list_active():
            raw_channel_id = giveaway.data.get("channel_id")
            if raw_channel_id in (None, ""):
                continue
            key = str(raw_channel_id).strip()
            by_channel.setdefault(key, []).append(giveaway)
        return {
            channel_id: sorted(items, key=lambda item: item.created_at)
            for channel_id, items in by_channel.items()
            if len(items) > 1
        }
