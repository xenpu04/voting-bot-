from __future__ import annotations

import pytest
from services.community_service import CommunityService


class FakePremiumService:
    def __init__(self):
        self.calls = []

    async def activate_or_extend(self, **kwargs):
        self.calls.append(kwargs)


@pytest.mark.asyncio
async def test_daily_reward_is_idempotent(records):
    service = CommunityService(records, timezone_name="Asia/Kolkata")
    first, first_balance, day = await service.claim_daily(101)
    second, second_balance, same_day = await service.claim_daily(101)
    assert first is True
    assert second is False
    assert day == same_day
    assert first_balance == second_balance == 10


@pytest.mark.asyncio
async def test_referral_rewards_only_after_qualification_and_only_once(records):
    service = CommunityService(records, timezone_name="Asia/Kolkata")
    await records.save("BOT_USER", {"user_id": 111, "first_name": "Referrer"}, status="active")
    assert await service.register_referral(111, 222) is True
    assert await service.register_referral(333, 222) is False
    assert await service.balance(111) == 0
    assert await service.qualify_referral(222) is True
    assert await service.qualify_referral(222) is False
    assert await service.balance(111) == 25


@pytest.mark.asyncio
async def test_first_entry_mission_is_awarded_once(records):
    service = CommunityService(records, timezone_name="Asia/Kolkata")
    assert (await service.mission_status(123))[0]["eligible"] is False
    await records.save("PARTICIPANT", {"telegram_id": 123, "giveaway_id": "g1"}, status="approved")
    claimed, message, balance = await service.claim_mission(123, "first_entry")
    assert claimed is True
    assert balance == 20
    claimed_again, _, balance_again = await service.claim_mission(123, "first_entry")
    assert claimed_again is False
    assert balance_again == 20


@pytest.mark.asyncio
async def test_premium_credit_request_requires_owner_approval_and_debits_only_after(records, monkeypatch):
    from services import community_service as community_module
    monkeypatch.setattr(community_module.CONFIG, "owner_id", 123)
    service = CommunityService(records, timezone_name="Asia/Kolkata")
    await service._post_credit(456, 300, "fixture:credits", "Fixture balance")
    ok, _, request = await service.create_premium_request(456, 2)
    assert ok is True
    premium = FakePremiumService()
    assert await service.balance(456) == 300
    approved, _ = await service.process_premium_request(request.id, 999, True, premium)
    assert approved is False
    approved, message = await service.process_premium_request(request.id, 123, True, premium)
    assert approved is True
    assert len(premium.calls) == 1
    assert premium.calls[0]["duration_days"] == 2
    assert await service.balance(456) == 100
    assert "200 credits debited" in message
