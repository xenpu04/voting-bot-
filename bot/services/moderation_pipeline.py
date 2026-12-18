"""AI-first participant-name moderation with deterministic safety backstops.

Every submitted identity is sent to the configured policy-following AI.
Ordinary local blocklist matches are advisory only: the semantic classifier
decides whether the original name is actually a violation. Deterministic
link/contact and high-confidence prohibited-phrase checks remain safety
backstops. If AI is unavailable or uncertain, the entry stays pending.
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
        """Always ask AI; generic filter hits alone never reject a name.

        Local blocklists can contain broad, outdated, or context-free terms.
        They are not policy decisions and therefore cannot veto an AI SAFE
        verdict. Links/contact details and high-confidence, contextual severe
        matches remain deterministic violations. Ambiguous AI results queue
        for human review, while provider failures never auto-approve.
        """
        link_or_contact = (
            self.name_filter.contains_link_or_contact(name)
            if hasattr(self.name_filter, "contains_link_or_contact") else False
        )
        severe_match = (
            self.name_filter.severe_name_match(name)
            if hasattr(self.name_filter, "severe_name_match")
            else self.name_filter.permanent_ban_match(name)
            if hasattr(self.name_filter, "permanent_ban_match")
            else None
        )

        # Preserve original identity fields and detection-only variants.
        # The AI must judge meaning and context, not blindly trust local matches.
        ai_input = (
            self.name_filter.moderation_context(name)
            if hasattr(self.name_filter, "moderation_context") else name
        )
        try:
            classification, reason = await self.ai.classify_name(ai_input)
        except Exception:
            # A classifier exception is never permission to approve.
            classification, reason = Classification.UNCERTAIN, "AI request failed"

        if link_or_contact:
            return ModerationOutcome.REJECT, "Links and contact details are not allowed in participant names"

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
        # or human-review state. There is deliberately no offline auto-approve.
        return ModerationOutcome.MANUAL_REVIEW, reason or "AI moderation requires review"
