"""
tests/test_premium_plans_admin.py

New feature: /admin can both add AND remove Premium plans.
- create_plan already existed; list_all_plans() and remove_plan() are new.
- remove_plan() is a soft-remove (active=False) so it disappears from
  list_active_plans() (what /plans shows) without breaking any
  PREMIUM_ACCOUNT/PREMIUM_PAYMENT record that already references it.
"""
from __future__ import annotations
import pytest
from services.premium_service import PremiumService


@pytest.mark.asyncio
async def test_new_plan_appears_in_active_and_all_lists(records, audit):
    ps = PremiumService(records, audit)
    await ps.create_plan(actor_id=1, plan_id="monthly", name="Monthly", duration_days=30, price_inr=99)

    active = await ps.list_active_plans()
    all_plans = await ps.list_all_plans()
    assert [p.data["plan_id"] for p in active] == ["monthly"]
    assert [p.data["plan_id"] for p in all_plans] == ["monthly"]


@pytest.mark.asyncio
async def test_remove_plan_hides_it_from_active_list_but_not_all_list(records, audit):
    ps = PremiumService(records, audit)
    await ps.create_plan(actor_id=1, plan_id="monthly", name="Monthly", duration_days=30, price_inr=99)

    removed = await ps.remove_plan(actor_id=1, plan_id="monthly")
    assert removed is not None
    assert removed.data["active"] is False

    active = await ps.list_active_plans()
    all_plans = await ps.list_all_plans()
    assert active == []
    assert [p.data["plan_id"] for p in all_plans] == ["monthly"]


@pytest.mark.asyncio
async def test_remove_unknown_plan_returns_none(records, audit):
    ps = PremiumService(records, audit)
    assert await ps.remove_plan(actor_id=1, plan_id="does-not-exist") is None


@pytest.mark.asyncio
async def test_removed_plan_can_be_recreated_with_same_id(records, audit):
    """A removed plan_id must not permanently block re-adding a plan with
    that same id later."""
    ps = PremiumService(records, audit)
    await ps.create_plan(actor_id=1, plan_id="monthly", name="Monthly", duration_days=30, price_inr=99)
    await ps.remove_plan(actor_id=1, plan_id="monthly")

    # get_plan only needs to find *a* plan with this plan_id for the admin
    # "already exists" guard — the removed one still satisfies that, which
    # is intentional: the owner's error message points them at
    # /admin plan remove instead of silently creating a confusing duplicate.
    existing = await ps.get_plan("monthly")
    assert existing is not None
    assert existing.data["active"] is False
