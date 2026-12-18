"""
services/moderation_pipeline.py
Name-only moderation pipeline:
1. Deterministic URL/contact and configured local-rule checks.
2. One Groq GPT-OSS-Safeguard classification for the submitted name.
3. Uncertain/ambiguous/API-limited results go to a human review queue.

A participant's language/country never determines eligibility. Severe results
reject only this entry; the Telegram account is never banned.
"""
from __future__ import annotations
from enum import Enum

from services.name_filter import NameFilter
from services.ai_moderation import AiModerationService, Classification


class ModerationOutcome(str, Enum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    SEVERE_REJECT = "SEVERE_REJECT"
    # Backward-compatible alias for older callers; no account ban is applied.
    PERMANENT_BAN = "SEVERE_REJECT"
    MANUAL_REVIEW = "MANUAL_REVIEW"


class ModerationPipeline:
    def __init__(self, name_filter: NameFilter, ai: AiModerationService):
        self.name_filter = name_filter
        self.ai = ai

    async def evaluate(self, name: str) -> tuple[ModerationOutcome, str]:
        # Links/contact details are deterministic and rejected before any AI call.
        if hasattr(self.name_filter, "contains_link_or_contact") and self.name_filter.contains_link_or_contact(name):
            return ModerationOutcome.REJECT, "Links and contact details are not allowed in participant names"

        # Owner-maintained reserved names stay deterministic. A lone role-like
        # word can also be a legitimate name, so it is held for human review.
        blocked_name_match = (
            self.name_filter.blocked_name_match(name)
            if hasattr(self.name_filter, "blocked_name_match") else None
        )
        if blocked_name_match:
            if blocked_name_match in {"admin", "moderator"}:
                return ModerationOutcome.MANUAL_REVIEW, "A reserved or role-like name needs human review"
            return ModerationOutcome.REJECT, "A reserved support or owner identity is not allowed"
        if blocked_name_match is None and self.name_filter.is_blocked(name):
            return ModerationOutcome.REJECT, "Blocked by local name filter"

        severe_match = (
            self.name_filter.severe_name_match(name)
            if hasattr(self.name_filter, "severe_name_match")
            else self.name_filter.permanent_ban_match(name)
            if hasattr(self.name_filter, "permanent_ban_match")
            else None
        )
        if severe_match:
            category = self.name_filter.category_for_match(severe_match)
            return ModerationOutcome.SEVERE_REJECT, category

        review_match = (
            self.name_filter.review_rule_match(name)
            if hasattr(self.name_filter, "review_rule_match") else None
        )

        # Run the policy-following AI classifier for every non-deterministic
        # entry, including conventional personal names. This lets the model
        # read the original script and the detection-only variants instead of
        # silently bypassing AI whenever a name looks familiar.
        ai_input = (
            self.name_filter.moderation_context(name)
            if hasattr(self.name_filter, "moderation_context") else name
        )
        classification, reason = await self.ai.classify_name(ai_input)

        if classification in (Classification.SEVERE_REJECT, Classification.PERMANENT_BAN):
            return ModerationOutcome.SEVERE_REJECT, reason
        if classification == Classification.SAFE:
            # A high-confidence SAFE model verdict resolves fuzzy/local
            # similarity hints; those hints alone must not force a false
            # positive manual review.
            return ModerationOutcome.APPROVE, reason
        if classification == Classification.REJECT:
            return ModerationOutcome.REJECT, reason

        # If the AI provider is absent, cooling down, or at its documented
        # request capacity, allow only a conservative personal-name shape
        # through the local fallback. Anything promotional, symbol-heavy,
        # numeric, ambiguous, or close to a high-risk local term stays held.
        retryable_prefixes = (
            "AI moderation not configured",
            "Name moderation capacity reached",
            "Groq moderation quota cooldown",
            "All API keys temporarily unavailable",
            "AI request timed out",
            "AI request failed",
        )
        provider_unavailable = any(str(reason or "").startswith(prefix) for prefix in retryable_prefixes)
        if (
            provider_unavailable
            and not review_match
            and hasattr(self.name_filter, "is_plain_display_name")
            and self.name_filter.is_plain_display_name(name)
        ):
            return (
                ModerationOutcome.APPROVE,
                "Conservative personal-name format passed offline fallback while AI was unavailable",
            )

        # Ambiguous, low-confidence, malformed, rate-limited, or unavailable
        # non-name-like submissions stay pending for review/retry. Never
        # auto-approve an unusual name simply because the provider failed.
        return ModerationOutcome.MANUAL_REVIEW, reason
