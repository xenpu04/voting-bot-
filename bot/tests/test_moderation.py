import pytest
from services.name_filter import NameFilter
from services.moderation_pipeline import ModerationPipeline, ModerationOutcome
from services.ai_moderation import Classification


class FakeAi:
    """Lets tests control AI responses without calling Google."""
    def __init__(self, first, second=None, reason="fake"):
        self.first = first
        self.second = second or first
        self.reason = reason
        self.calls = []

    async def classify_name(self, name):
        self.calls.append(name)
        return self.first, self.reason

    async def double_check(self, name):
        return self.second, "fake"


@pytest.mark.asyncio
async def test_local_filter_remains_a_veto_but_ai_is_still_called(tmp_path):
    path = tmp_path / "blocked.txt"
    path.write_text("badname\n")
    nf = NameFilter(str(path))
    ai = FakeAi(Classification.SAFE)
    pipeline = ModerationPipeline(nf, ai)
    outcome, _ = await pipeline.evaluate("BadName")
    assert outcome == ModerationOutcome.REJECT
    assert len(ai.calls) == 1


@pytest.mark.asyncio
async def test_ai_safe_approves(tmp_path):
    nf = NameFilter(str(tmp_path / "blocked.txt"))
    pipeline = ModerationPipeline(nf, FakeAi(Classification.SAFE))
    outcome, _ = await pipeline.evaluate("Rahul")
    assert outcome == ModerationOutcome.APPROVE


@pytest.mark.asyncio
async def test_ai_uncertain_goes_to_manual_review(tmp_path):
    nf = NameFilter(str(tmp_path / "blocked.txt"))
    pipeline = ModerationPipeline(nf, FakeAi(Classification.UNCERTAIN))
    outcome, _ = await pipeline.evaluate("Some_Name")
    assert outcome == ModerationOutcome.MANUAL_REVIEW


@pytest.mark.asyncio
async def test_suspicious_result_routes_to_manual_review_without_second_api_call(tmp_path):
    nf = NameFilter(str(tmp_path / "blocked.txt"))
    pipeline = ModerationPipeline(nf, FakeAi(Classification.SUSPICIOUS, Classification.SAFE))
    outcome, _ = await pipeline.evaluate("Borderline_Name")
    assert outcome == ModerationOutcome.MANUAL_REVIEW


@pytest.mark.asyncio
async def test_suspicious_twice_goes_to_manual_review(tmp_path):
    nf = NameFilter(str(tmp_path / "blocked.txt"))
    pipeline = ModerationPipeline(nf, FakeAi(Classification.SUSPICIOUS, Classification.SUSPICIOUS))
    outcome, _ = await pipeline.evaluate("Borderline_Name")
    assert outcome == ModerationOutcome.MANUAL_REVIEW


@pytest.mark.asyncio
async def test_ai_severe_verdict_uses_severe_reject_outcome(tmp_path):
    nf = NameFilter(str(tmp_path / "blocked.txt"))
    pipeline = ModerationPipeline(nf, FakeAi(Classification.SEVERE_REJECT))
    outcome, reason = await pipeline.evaluate("coded_illegal_offer")
    assert outcome == ModerationOutcome.SEVERE_REJECT
    assert reason == "fake"


@pytest.mark.asyncio
async def test_suspicious_result_does_not_trigger_second_quota_limited_call(tmp_path):
    nf = NameFilter(str(tmp_path / "blocked.txt"))
    pipeline = ModerationPipeline(
        nf, FakeAi(Classification.SUSPICIOUS, Classification.SEVERE_REJECT)
    )
    outcome, _ = await pipeline.evaluate("ambiguous_name")
    assert outcome == ModerationOutcome.MANUAL_REVIEW



@pytest.mark.asyncio
async def test_high_confidence_ai_safe_resolves_ambiguous_single_word_rule(tmp_path):
    path = tmp_path / "severe.txt"
    path.write_text("cocaine\n")
    nf = NameFilter(str(tmp_path / "blocked.txt"), str(path))
    pipeline = ModerationPipeline(nf, FakeAi(Classification.SAFE))
    outcome, reason = await pipeline.evaluate("Cocaine")

    assert outcome == ModerationOutcome.APPROVE
    assert reason == "fake"


@pytest.mark.asyncio
async def test_clear_local_severe_rule_overrides_ai_safe_but_still_calls_ai(tmp_path):
    path = tmp_path / "severe.txt"
    path.write_text("red badge service\n")
    nf = NameFilter(str(tmp_path / "blocked.txt"), str(path))
    ai = FakeAi(Classification.SAFE)
    outcome, _ = await ModerationPipeline(nf, ai).evaluate("red.badge.service")
    assert outcome == ModerationOutcome.SEVERE_REJECT
    assert len(ai.calls) == 1


@pytest.mark.asyncio
async def test_fuzzy_single_word_match_routes_to_review_only(tmp_path):
    path = tmp_path / "severe.txt"
    path.write_text("cocaine\n")
    nf = NameFilter(str(tmp_path / "blocked.txt"), str(path))
    assert nf.review_rule_match("cocain") == "cocaine"
    assert nf.severe_name_match("cocain") is None


def test_unicode_name_is_preserved_without_confusable_rewrite(tmp_path):
    from services.name_filter import _normalize_rule_text
    original = "Алексей"
    assert _normalize_rule_text(original) == original.casefold()



@pytest.mark.asyncio
async def test_ambiguous_role_word_is_reviewed_not_rejected(tmp_path):
    blocked = tmp_path / "blocked.txt"
    blocked.write_text("admin\nmoderator\ntelegram support\n", encoding="utf-8")
    nf = NameFilter(str(blocked))
    pipeline = ModerationPipeline(nf, FakeAi(Classification.SAFE))
    outcome, reason = await pipeline.evaluate("Admin")
    assert outcome == ModerationOutcome.MANUAL_REVIEW
    assert "review" in reason.casefold()


@pytest.mark.asyncio
async def test_role_word_inside_legitimate_name_is_reviewed_not_hard_rejected(tmp_path):
    blocked = tmp_path / "blocked.txt"
    blocked.write_text("admin\nmoderator\ntelegram support\n", encoding="utf-8")
    nf = NameFilter(str(blocked))
    pipeline = ModerationPipeline(nf, FakeAi(Classification.SAFE))
    outcome, _ = await pipeline.evaluate("Aarav Admin")
    assert outcome == ModerationOutcome.MANUAL_REVIEW


@pytest.mark.asyncio
async def test_multiword_support_impersonation_rule_still_rejects(tmp_path):
    blocked = tmp_path / "blocked.txt"
    blocked.write_text("admin\nmoderator\ntelegram support\n", encoding="utf-8")
    nf = NameFilter(str(blocked))
    pipeline = ModerationPipeline(nf, FakeAi(Classification.SAFE))
    outcome, _ = await pipeline.evaluate("Telegram Support")
    assert outcome == ModerationOutcome.REJECT

@pytest.mark.asyncio
async def test_ai_checks_ordinary_names_in_multiple_scripts_when_configured(tmp_path):
    nf = NameFilter(str(tmp_path / "blocked.txt"), str(tmp_path / "severe.txt"))
    ai = FakeAi(Classification.SAFE)
    pipeline = ModerationPipeline(nf, ai)
    for name in ("Vasu Rathore", "Nikolai", "आरव शर्मा", "Алексей Иванов", "محمد علي"):
        outcome, _reason = await pipeline.evaluate(name)
        assert outcome == ModerationOutcome.APPROVE
    assert len(ai.calls) == 5


@pytest.mark.asyncio
async def test_ai_receives_submitted_name_and_detection_context(tmp_path):
    import json
    nf = NameFilter(str(tmp_path / "blocked.txt"), str(tmp_path / "severe.txt"))
    ai = FakeAi(Classification.SAFE)
    pipeline = ModerationPipeline(nf, ai)
    identity = "Profile name: Rahul Kumar\nUsername: rahul_kumar\nSubmitted entry name: Vasu Rathore"
    outcome, _ = await pipeline.evaluate(identity)
    assert outcome == ModerationOutcome.APPROVE
    payload = json.loads(ai.calls[0])
    assert payload["identity_fields"][-1]["original"] == "Vasu Rathore"


@pytest.mark.asyncio
async def test_unavailable_ai_never_auto_approves_even_plain_names(tmp_path):
    nf = NameFilter(str(tmp_path / "blocked.txt"), str(tmp_path / "severe.txt"))
    ai = FakeAi(Classification.UNCERTAIN, reason="AI moderation not configured")
    pipeline = ModerationPipeline(nf, ai)
    plain_outcome, _ = await pipeline.evaluate("Rahul Kumar")
    unusual_outcome, _ = await pipeline.evaluate("Some_Name")
    assert plain_outcome == ModerationOutcome.MANUAL_REVIEW
    assert unusual_outcome == ModerationOutcome.MANUAL_REVIEW
    assert len(ai.calls) == 2


@pytest.mark.asyncio
async def test_ai_is_called_even_for_url_and_high_risk_local_matches(tmp_path):
    blocked = tmp_path / "blocked.txt"
    severe = tmp_path / "severe.txt"
    severe.write_text("red badge service\n", encoding="utf-8")
    nf = NameFilter(str(blocked), str(severe))
    ai = FakeAi(Classification.SAFE)
    pipeline = ModerationPipeline(nf, ai)

    url_outcome, _ = await pipeline.evaluate("example.com")
    severe_outcome, _ = await pipeline.evaluate("red badge service")

    assert url_outcome == ModerationOutcome.REJECT
    assert severe_outcome == ModerationOutcome.SEVERE_REJECT
    assert len(ai.calls) == 2


def test_ai_detection_variants_include_spacing_confusables_and_unicode_styles(tmp_path):
    import json
    nf = NameFilter(str(tmp_path / "blocked.txt"), str(tmp_path / "severe.txt"))
    context = json.loads(nf.moderation_context("𝖱𝖾𝖽 𝖡𝖺𝖽𝗀𝖾"))
    field = context["identity_fields"][0]
    assert field["original"] == "𝖱𝖾𝖽 𝖡𝖺𝖽𝗀𝖾"
    assert field["normalized"] == "red badge"
    spaced = nf._ai_detection_variants("a l p h a")
    confusable = nf._ai_detection_variants("аlphа")
    assert "alpha" in spaced
    assert "alpha" in confusable


@pytest.mark.asyncio
async def test_ai_exception_never_offline_approves_a_plain_name(tmp_path):
    class BrokenAi:
        async def classify_name(self, _name):
            raise RuntimeError("provider unavailable")

    nf = NameFilter(str(tmp_path / "blocked.txt"), str(tmp_path / "severe.txt"))
    outcome, _ = await ModerationPipeline(nf, BrokenAi()).evaluate("Rahul Kumar")
    assert outcome == ModerationOutcome.MANUAL_REVIEW


@pytest.mark.asyncio
async def test_harmless_unusual_names_in_multiple_scripts_are_approved_when_ai_says_safe(tmp_path):
    nf = NameFilter(str(tmp_path / "blocked.txt"), str(tmp_path / "severe.txt"))
    ai = FakeAi(Classification.SAFE)
    pipeline = ModerationPipeline(nf, ai)

    for name in ("અનન્ય", "अनोखा", "أسماء", "Алина", "Nᴀᴍᴇ ✧", "xX_QuietFox_Xx"):
        outcome, _reason = await pipeline.evaluate(name)
        assert outcome == ModerationOutcome.APPROVE

    assert len(ai.calls) == 6
