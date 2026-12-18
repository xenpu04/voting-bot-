"""AI-first participant-name moderation with deterministic safety backstops.

Every submitted identity is sent to the configured policy-following AI.
Local checks add deterministic safety signals but never provide an offline
approval path. If AI is unavailable or uncertain, the entry stays pending.
"""
from __future__ import annotations

from enum import Enum

from services.name_filter import NameFilter
from services.ai_moderation import AiModerationService, Classification


class ModerationOutcome(str, Enum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    SEVERE_REJECT = "SEVERE_REJECT"
    # Backward-compatible alias; the Telegram account is never banned.
    PERMANENT_BAN = "SEVERE_REJECT"
    MANUAL_REVIEW = "MANUAL_REVIEW"


class ModerationPipeline:
    def __init__(self, name_filter: NameFilter, ai: AiModerationService):
        self.name_filter = name_filter
        self.ai = ai

    async def evaluate(self, name: str) -> tuple[ModerationOutcome, str]:
        """Always ask AI, then apply deterministic safety vetoes.

        Exact local detections (links, reserved impersonation names and
        high-confidence prohibited phrases) remain hard safety backstops,
        even if the model mistakenly returns SAFE. Fuzzy one-word matches
        are clues only and may be cleared by a high-confidence AI SAFE result.
        """
        link_or_contact = (
            self.name_filter.contains_link_or_contact(name)
            if hasattr(self.name_filter, "contains_link_or_contact") else False
        )
        blocked_name_match = (
            self.name_filter.blocked_name_match(name)
            if hasattr(self.name_filter, "blocked_name_match") else None
        )
        blocked_fallback = (
            self.name_filter.is_blocked(name)
            if blocked_name_match is None and hasattr(self.name_filter, "is_blocked")
            else False
        )
        severe_match = (
            self.name_filter.severe_name_match(name)
            if hasattr(self.name_filter, "severe_name_match")
            else self.name_filter.permanent_ban_match(name)
            if hasattr(self.name_filter, "permanent_ban_match")
            else None
        )

        # Original identity fields and detection-only variants remain separate;
        # the model must judge the original meaning, not blindly trust variants.
        ai_input = (
            self.name_filter.moderation_context(name)
            if hasattr(self.name_filter, "moderation_context") else name
        )
        try:
            classification, reason = await self.ai.classify_name(ai_input)
        except Exception:
            # A classifier exception is never permission to approve.
            classification, reason = Classification.UNCERTAIN, "AI request failed"

        # Deterministic vetoes run after the AI call so every entry is
        # AI-assessed, and a malicious submission cannot bypass them by
        # persuading the model to return SAFE.
        if link_or_contact:
            return ModerationOutcome.REJECT, "Links and contact details are not allowed in participant names"

        if blocked_name_match:
            if blocked_name_match in {"admin", "moderator"}:
                return ModerationOutcome.MANUAL_REVIEW, "A reserved or role-like name needs human review"
            return ModerationOutcome.REJECT, "A reserved support or owner identity is not allowed"
        if blocked_fallback:
            return ModerationOutcome.REJECT, "Blocked by local name filter"

        if severe_match:
            category = self.name_filter.category_for_match(severe_match)
            return ModerationOutcome.SEVERE_REJECT, category

        if classification in (Classification.SEVERE_REJECT, Classification.PERMANENT_BAN):
            return ModerationOutcome.SEVERE_REJECT, reason
        if classification == Classification.REJECT:
            return ModerationOutcome.REJECT, reason
        if classification == Classification.SAFE:
            return ModerationOutcome.APPROVE, reason

        # SUSPICIOUS, malformed output, low confidence, absent credentials,
        # 429 cooldowns and network failures all fail closed into a retryable
        # or human-review state. There is deliberately no local auto-approve.
        return ModerationOutcome.MANUAL_REVIEW, reason or "AI moderation requires review"
