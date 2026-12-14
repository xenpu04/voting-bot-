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
    from config import CONFIG
    service = CommunityService(records, timezone_name="Asia/Kolkata")
    await service._post_credit(456, 300, "fixture:credits", "Fixture balance")
    ok, _, request = await service.create_premium_request(456, 2)
    assert ok is True
    premium = FakePremiumService()
    assert await service.balance(456) == 300
    owner_id = int(CONFIG.owner_id)
    approved, _ = await service.process_premium_request(request.id, owner_id + 1, True, premium)
    assert approved is False
    approved, message = await service.process_premium_request(request.id, owner_id, True, premium)
    assert approved is True
    assert len(premium.calls) == 1
    assert premium.calls[0]["duration_days"] == 2
    assert await service.balance(456) == 100
    assert "200 credits debited" in message



@pytest.mark.asyncio
async def test_owner_reward_settings_persist_and_apply_to_future_claims(records):
    service = CommunityService(records, timezone_name="Asia/Kolkata")
    await service.set_reward_setting("daily_reward", 17)
    await service.set_reward_setting("mission_reward", 42, "first_entry")
    await service.set_reward_setting("mission_label", "First verified entry", "first_entry")
    await service.set_reward_setting("premium_credits_per_day", 150)
    await service.set_reward_setting("premium_max_days", 12)

    # A fresh service instance simulates a process restart over the same
    # persistent records store.
    restored = CommunityService(records, timezone_name="Asia/Kolkata")
    settings = await restored.get_reward_settings()
    assert settings["daily_reward"] == 17
    assert settings["missions"]["first_entry"]["reward"] == 42
    assert settings["missions"]["first_entry"]["label"] == "First verified entry"
    assert settings["premium_credits_per_day"] == 150
    assert settings["premium_max_days"] == 12

    created, balance, _ = await restored.claim_daily(701)
    assert created is True
    assert balance == 17

    await records.save("PARTICIPANT", {"telegram_id": 702, "giveaway_id": "g2"}, status="approved")
    claimed, _, balance = await restored.claim_mission(702, "first_entry")
    assert claimed is True
    assert balance == 42

    await restored._post_credit(703, 1000, "fixture:premium", "Fixture Premium balance")
    ok, _, request = await restored.create_premium_request(703, 2)
    assert ok is True
    assert request.data["credits"] == 300


@pytest.mark.asyncio
async def test_owner_reward_toggles_block_new_claims_and_attributions(records):
    service = CommunityService(records, timezone_name="Asia/Kolkata")
    await service.set_reward_setting("daily_enabled", "off")
    created, balance, _ = await service.claim_daily(801)
    assert created is False
    assert balance == 0

    await service.set_reward_setting("mission_enabled", "off", "first_entry")
    await records.save("PARTICIPANT", {"telegram_id": 802, "giveaway_id": "g3"}, status="approved")
    claimed, message, balance = await service.claim_mission(802, "first_entry")
    assert claimed is False
    assert "unavailable" in message.lower()
    assert balance == 0

    await records.save("BOT_USER", {"user_id": 803}, status="active")
    await service.set_reward_setting("referral_enabled", "off")
    assert await service.register_referral(803, 804) is False


@pytest.mark.asyncio
async def test_reward_settings_reject_unsafe_or_unknown_values(records):
    service = CommunityService(records, timezone_name="Asia/Kolkata")
    with pytest.raises(ValueError):
        await service.set_reward_setting("daily_reward", 0)
    with pytest.raises(ValueError):
        await service.set_reward_setting("premium_max_days", 31)
    with pytest.raises(ValueError):
        await service.set_reward_setting("mission_enabled", "maybe", "first_entry")
    with pytest.raises(ValueError):
        await service.set_reward_setting("mission_reward", 50, "unknown")
    with pytest.raises(ValueError):
        await service.set_reward_setting("mission_label", "x", "first_entry")



@pytest.mark.asyncio
async def test_referral_reward_is_locked_when_invitation_is_registered(records):
    service = CommunityService(records, timezone_name="Asia/Kolkata")
    await records.save("BOT_USER", {"user_id": 901, "first_name": "Referrer"}, status="active")
    await service.set_reward_setting("referral_reward", 33)

    assert await service.register_referral(901, 902) is True
    # Changing the configured rate later must not rewrite the reward already
    # attached to this invitation.
    await service.set_reward_setting("referral_reward", 55)

    assert await service.qualify_referral(902) is True
    assert await service.balance(901) == 33

    await records.save("BOT_USER", {"user_id": 903, "first_name": "Other"}, status="active")
    assert await service.register_referral(903, 904) is True
    assert await service.qualify_referral(904) is True
    assert await service.balance(903) == 55
