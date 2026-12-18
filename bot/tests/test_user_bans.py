from __future__ import annotations

import pytest
from services.ai_moderation import Classification
from services.moderation_pipeline import ModerationPipeline
from services.name_filter import NameFilter
from services.participant_service import ParticipantService


class SafeAi:
    async def classify_name(self, _name):
        return Classification.SAFE, "safe"

    async def double_check(self, _name):
        return Classification.SAFE, "safe"


class ShouldNotBan:
    def is_banned(self, _user_id):
        raise AssertionError("name moderation must never query account bans")

    async def ban_user(self, *_args, **_kwargs):
        raise AssertionError("name moderation must never create account bans")


@pytest.mark.asyncio
async def test_severe_name_rejects_only_this_entry_and_does_not_ban_user(records, audit, tmp_path):
    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("csam\ndrug dealer\ncredential theft service\n", encoding="utf-8")
    name_filter = NameFilter(str(ordinary), str(severe))
    participants = ParticipantService(records, audit, ModerationPipeline(name_filter, SafeAi()), user_ban_service=ShouldNotBan())

    participant, status = await participants.register("giveaway-severe", 98765, "CSAM_2025")

    assert status == "severe_rejected"
    assert participant.status == "rejected"
    assert participant.data["severe_moderation"] is True
    assert participant.data["moderation_category"] == "Child-safety exploitation category"
    assert "permanent_ban" not in participant.data
    assert await participants.get_active_entry("giveaway-severe", 98765) is None

    # The same Telegram account remains free to enter another giveaway with a safe name.
    repeated, repeated_status = await participants.register("giveaway-safe", 98765, "Rahul Kumar")
    assert repeated_status == "approved"
    assert repeated.status == "approved"


@pytest.mark.asyncio
async def test_severe_name_does_not_cancel_other_approved_giveaway_entries(records, audit, tmp_path):
    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("csam\n", encoding="utf-8")
    participants = ParticipantService(
        records, audit, ModerationPipeline(NameFilter(str(ordinary), str(severe)), SafeAi())
    )

    valid, valid_status = await participants.register("giveaway-old", 31415, "Alice")
    assert valid_status == "approved"

    flagged, flagged_status = await participants.register("giveaway-new", 31415, "CSAM")
    assert flagged_status == "severe_rejected"
    assert flagged.status == "rejected"

    unaffected = await records.get(valid.id)
    assert unaffected.status == "approved"
    assert unaffected.data.get("disqualified") is not True


@pytest.mark.asyncio
async def test_ai_severe_verdict_rejects_entry_without_account_ban(records, audit, tmp_path):
    class SevereAi:
        async def classify_name(self, _name):
            return Classification.SEVERE_REJECT, "high confidence prohibited promotion"

        async def double_check(self, _name):
            return Classification.SEVERE_REJECT, "high confidence prohibited promotion"

    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("", encoding="utf-8")
    participants = ParticipantService(
        records, audit, ModerationPipeline(NameFilter(str(ordinary), str(severe)), SevereAi())
    )

    participant, status = await participants.register("giveaway-ai-severe", 998877, "unfamiliar coded name")

    assert status == "severe_rejected"
    assert participant.status == "rejected"
    assert participant.data["severe_moderation"] is True
    assert participant.data["moderation_category"].startswith("High-confidence")


@pytest.mark.asyncio
async def test_severe_category_mapping_does_not_echo_prohibited_term(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("csam\ndrug dealer\ncredential theft service\n", encoding="utf-8")
    name_filter = NameFilter(str(ordinary), str(severe))

    match = name_filter.severe_name_match("credential.theft.service")
    category = name_filter.category_for_match(match)
    assert category == "Malicious cybercrime-promotion category"
    assert "credential" not in category.lower()


def test_drug_match_maps_to_drug_trade_category_without_echoing_term(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("drug dealer\ncocaine\n", encoding="utf-8")
    name_filter = NameFilter(str(ordinary), str(severe))

    match = name_filter.severe_name_match("drug.dealer")
    category = name_filter.category_for_match(match)
    assert category == "Illegal drug-trade category"
    assert "drug dealer" not in category.lower()



def test_contextual_child_safety_trade_abbreviation_is_rejected_but_standalone_is_not(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("csam\n", encoding="utf-8")
    name_filter = NameFilter(str(ordinary), str(severe))

    trade_match = name_filter.severe_name_match("CP SELL")
    assert trade_match == "child safety trade-promotion category"
    assert name_filter.category_for_match(trade_match) == "Child-safety exploitation category"

    # A short ambiguous acronym on its own is not sufficient evidence.
    assert name_filter.severe_name_match("CP") is None



@pytest.mark.asyncio
async def test_profile_identity_context_catches_commercialised_child_safety_acronym(records, audit, tmp_path):
    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("csam\n", encoding="utf-8")
    pipeline = ModerationPipeline(NameFilter(str(ordinary), str(severe)), SafeAi())
    participants = ParticipantService(records, audit, pipeline)

    flagged, status = await participants.register(
        "giveaway-profile-context",
        445566,
        "Aarav",
        identity_text="\n".join(["Profile name: Aarav", "Username: sample", "Submitted entry name: CP SELL"]),
    )
    assert status == "severe_rejected"
    assert flagged.status == "rejected"
    assert flagged.data["name"] == "Aarav"


@pytest.mark.asyncio
async def test_standalone_ambiguous_acronym_is_not_severely_rejected(records, audit, tmp_path):
    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("csam\n", encoding="utf-8")
    pipeline = ModerationPipeline(NameFilter(str(ordinary), str(severe)), SafeAi())
    participants = ParticipantService(records, audit, pipeline)

    entry, status = await participants.register(
        "giveaway-profile-ambiguous",
        445567,
        "CP",
        identity_text="CP",
    )
    assert status == "approved"
    assert entry.status == "approved"



@pytest.mark.asyncio
async def test_normal_telegram_username_is_not_treated_as_contact_information(records, audit, tmp_path):
    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("", encoding="utf-8")
    pipeline = ModerationPipeline(NameFilter(str(ordinary), str(severe)), SafeAi())
    participants = ParticipantService(records, audit, pipeline)

    entry, status = await participants.register(
        "giveaway-profile-username",
        445568,
        "Aarav",
        identity_text="\n".join([
            "Profile name: Aarav Kumar",
            "Username: aarav_kumar123",
            "Submitted entry name: Aarav",
        ]),
    )
    assert status == "approved"
    assert entry.data["name"] == "Aarav"



def test_ambiguous_single_word_is_review_only_but_clear_phrase_is_severe(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("cocaine\ndrug dealer\n", encoding="utf-8")
    name_filter = NameFilter(str(ordinary), str(severe))

    assert name_filter.severe_name_match("Cocaine") is None
    assert name_filter.review_rule_match("Cocaine") == "cocaine"
    assert name_filter.severe_name_match("cocain") is None
    assert name_filter.review_rule_match("cocain") == "cocaine"
    assert name_filter.severe_name_match("drug.dealer") == "drug dealer"


def test_trade_context_must_be_in_same_identity_field(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("csam\n", encoding="utf-8")
    name_filter = NameFilter(str(ordinary), str(severe))

    mixed_fields = "Profile name: CP\nUsername: seller\nSubmitted entry name: Aarav"
    assert name_filter.severe_name_match(mixed_fields) is None
    same_field = "Profile name: CP SELL\nUsername: normaluser"
    assert name_filter.severe_name_match(same_field) == "child safety trade-promotion category"


def test_normal_unicode_and_indic_names_remain_in_their_scripts():
    from services.name_filter import _normalize_rule_text
    assert _normalize_rule_text("Алексей") == "алексей"
    assert _normalize_rule_text("आरव") == "आरव"
    assert _normalize_rule_text("José") == "jose"



def test_punctuation_obfuscation_is_detected_in_same_identity_field(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("restricted phrase\n", encoding="utf-8")
    name_filter = NameFilter(str(ordinary), str(severe))

    # Detection-only normalization recognizes formatting changes.
    assert name_filter.severe_name_match("R.E.S.T.R.I.C.T.E.D P.H.R.A.S.E") == "restricted phrase"


def test_context_cannot_be_borrowed_from_a_different_identity_field(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    ordinary.write_text("", encoding="utf-8")
    severe.write_text("restrictedmarker\n", encoding="utf-8")
    name_filter = NameFilter(str(ordinary), str(severe))

    mixed_fields = "Profile name: restrictedmarker\nUsername: seller\nSubmitted entry name: Aarav"
    assert name_filter.severe_name_match(mixed_fields) is None


@pytest.mark.asyncio
async def test_explicit_owner_ban_is_persistent_and_can_be_revoked(records):
    from services.user_ban_service import PersistentUserBanService

    bans = PersistentUserBanService(records, exempt_user_ids={111})
    assert await bans.ban_user(222, "owner_action", actor_id=111) is True
    assert bans.is_banned(222) is True

    restored = PersistentUserBanService(records, exempt_user_ids={111})
    assert await restored.load() == 1
    assert restored.is_banned(222) is True

    assert await restored.unban_user(222, actor_id=111, reason_code="owner_restore") is True
    assert restored.is_banned(222) is False

    after_restart = PersistentUserBanService(records, exempt_user_ids={111})
    assert await after_restart.load() == 0


@pytest.mark.asyncio
async def test_explicit_owner_ban_never_bans_the_main_owner(records):
    from services.user_ban_service import PersistentUserBanService

    bans = PersistentUserBanService(records, exempt_user_ids={111})
    assert await bans.ban_user(111, "owner_action", actor_id=111) is False
    assert await bans.unban_user(111, actor_id=111, reason_code="owner_restore") is False
    assert bans.is_banned(111) is False


@pytest.mark.asyncio
async def test_legacy_name_moderation_ban_record_is_not_restored_as_account_ban(records):
    from services.user_ban_service import PersistentUserBanService

    await records.save(
        "USER_BAN",
        {
            "telegram_id": 333,
            "reason_code": "legacy_name_flag",
            "source": "display_name_moderation",
            "permanent": True,
        },
        status="permanent",
    )
    service = PersistentUserBanService(records, exempt_user_ids={111})
    assert await service.load() == 0
    assert service.is_banned(333) is False
