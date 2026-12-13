"""Conservative local-plus-AI name moderation pipeline."""
from __future__ import annotations
from enum import Enum
from services.ai_moderation import Classification
class ModerationOutcome(str,Enum):
    APPROVE="APPROVE"; REJECT="REJECT"; SEVERE_REJECT="SEVERE_REJECT"; PERMANENT_BAN="SEVERE_REJECT"; MANUAL_REVIEW="MANUAL_REVIEW"
class ModerationPipeline:
    def __init__(self,name_filter,ai): self.name_filter=name_filter; self.ai=ai
    async def evaluate(self,name):
        if self.name_filter.contains_link_or_contact(name): return ModerationOutcome.REJECT,"Links/contact details are not allowed"
        if self.name_filter.is_blocked(name): return ModerationOutcome.REJECT,"Blocked by local filter"
        match=self.name_filter.severe_name_match(name)
        if match: return ModerationOutcome.SEVERE_REJECT,self.name_filter.category_for_match(match)
        classification,reason=await self.ai.classify_name(name)
        if classification==Classification.SAFE: return ModerationOutcome.APPROVE,reason
        if classification==Classification.REJECT: return ModerationOutcome.REJECT,reason
        if classification in (Classification.SEVERE_REJECT,Classification.PERMANENT_BAN): return ModerationOutcome.SEVERE_REJECT,reason
        return ModerationOutcome.MANUAL_REVIEW,reason
