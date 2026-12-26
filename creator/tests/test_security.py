import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from app import main
from app.main import app, validate_telegram_init_data

client = TestClient(app)


def make_init_data(token: str, user_id: int = 123456) -> str:
    fields = {
        "auth_date": str(int(time.time())),
        "query_id": "AAFakeQuery",
        "user": json.dumps({"id": user_id, "first_name": "Test", "username": "test_creator"}, separators=(",", ":")),
    }
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def test_telegram_init_data_validates():
    result = validate_telegram_init_data(make_init_data("test-bot-token"), "test-bot-token")
    assert result["id"] == 123456


def test_telegram_init_data_rejects_wrong_token():
    init_data = make_init_data("right-token")
    try:
        validate_telegram_init_data(init_data, "wrong-token")
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 401
    else:
        raise AssertionError("Invalid initData was accepted")


def test_health_and_config():
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    config = client.get("/api/config")
    assert config.status_code == 200
    assert config.json()["email_login"] is False


def test_discovery_is_public_and_empty_by_default_or_sample_is_frontend_only():
    response = client.get("/api/discovery/giveaways")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_creator_routes_reject_missing_telegram_id():
    response = client.get("/api/creator/overview")
    assert response.status_code == 401


def test_master_routes_reject_missing_telegram_id():
    response = client.get("/api/master/overview")
    assert response.status_code == 401


def test_master_premium_cannot_be_granted_with_spoofed_user_header():
    response = client.post(
        "/api/master/premium/grant",
        json={"telegram_user_id": "123456", "days": 30},
        headers={"X-User-Id": "owner"},
    )
    assert response.status_code == 401


def test_start_profile_sync_is_numeric_id_based_and_idempotent():
    user = {"id": 781234567, "first_name": "Start User", "username": "start_user"}
    main.sync_telegram_user_profile(user)
    with main.db_conn() as db:
        first = db.execute("SELECT creator_id,first_name,username FROM creators WHERE telegram_user_id=?", (str(user["id"]),)).fetchone()
    assert first is not None
    creator_id = first["creator_id"]
    main.sync_telegram_user_profile({"id": user["id"], "first_name": "Updated User", "username": "updated_user"})
    with main.db_conn() as db:
        rows = db.execute("SELECT creator_id,first_name,username FROM creators WHERE telegram_user_id=?", (str(user["id"]),)).fetchall()
    assert len(rows) == 1
    assert rows[0]["creator_id"] == creator_id
    assert rows[0]["first_name"] == "Updated User"
    assert rows[0]["username"] == "updated_user"


def test_current_mini_app_uses_five_telegram_first_destinations_without_legacy_login():
    from pathlib import Path
    html = (Path(main.BASE_DIR) / "static" / "index.html").read_text()
    script = (Path(main.BASE_DIR) / "static" / "app.js").read_text()
    for page in ("home", "giveaways", "myvotes", "inbox", "settings"):
        assert f'id="page-{page}"' in html
        assert f'data-page="{page}"' in html
    assert 'id="bottomNav"' in html
    assert 'id="bottomCreate"' in html
    assert 'data-page="owner"' in html
    assert 'data-page="recovery"' not in html
    assert 'data-page="login"' not in html
    assert 'data-page="register"' not in html
    assert 'id="logoutButton"' not in html
    assert "sessionStorage" not in script
    assert "logoutButton" not in script
    assert "Recovery center" not in html
    assert "Guest explorer" not in html


def test_language_list_never_claims_unavailable_translations_are_ready(monkeypatch):
    monkeypatch.setattr(main, "TRANSLATION_API_URL", "")
    response = client.get("/api/translate/languages")
    assert response.status_code == 200
    payload = response.json()
    assert payload["available"] is False
    assert payload["provider"] == "not_configured"
    assert payload["languages"] == [{"code": "en", "name": "English"}]


def test_start_command_autofetches_user_profile_and_opens_mini_app(monkeypatch):
    import asyncio
    sent = []

    async def fake_send(token, chat_id, text, reply_markup=None):
        sent.append((token, chat_id, text, reply_markup))

    monkeypatch.setattr(main, "send_bot_message", fake_send)
    monkeypatch.setattr(main, "PUBLIC_BASE_URL", "https://creator.example")
    user_id = 781234568
    bot_row = {"owner_telegram_user_id": "999999", "creator_id": "CR-OWNER", "bot_record_id": "bot-record"}
    message = {
        "text": "/start",
        "chat": {"id": user_id, "type": "private"},
        "from": {"id": user_id, "first_name": "Mini App User", "username": "mini_user"},
    }
    asyncio.run(main.handle_bot_command(bot_row, message, "test-bot-token"))
    with main.db_conn() as db:
        profile = db.execute("SELECT telegram_user_id,first_name,username FROM creators WHERE telegram_user_id=?", (str(user_id),)).fetchone()
    assert profile is not None
    assert profile["first_name"] == "Mini App User"
    assert sent[0][1] == user_id
    assert sent[0][3]["inline_keyboard"][0][0]["web_app"]["url"] == "https://creator.example"


def test_production_frontend_has_no_fabricated_demo_data():
    from pathlib import Path
    script = (Path(main.BASE_DIR) / "static" / "app.js").read_text()
    html = (Path(main.BASE_DIR) / "static" / "index.html").read_text()
    assert "DEMO_MODE" not in script
    assert "sampleGiveaways" not in script
    assert "sampleWinnerReports" not in script
    assert "demo=1" not in script
    assert "Demo mode" not in html
    assert "Sample campaign" not in html


def test_mini_app_exposes_four_real_theme_preferences_without_translation_fallback():
    from pathlib import Path
    script = (Path(main.BASE_DIR) / "static" / "app.js").read_text()
    html = (Path(main.BASE_DIR) / "static" / "index.html").read_text()
    for theme in ("dusk", "light", "dark", "auto"):
        assert f'data-theme-choice="{theme}"' in html
    assert '"/api/creator/preferences"' in script
    assert 'onEvent?.("themeChanged"' in script
    assert "api.mymemory.translated.net" not in script



def test_mini_app_never_submits_votes_directly():
    from pathlib import Path
    html = (Path(main.BASE_DIR) / "static" / "index.html").read_text()
    script = (Path(main.BASE_DIR) / "static" / "app.js").read_text()
    assert "This Mini App does not submit votes" in html or "Voting takes place" in html
    assert "Submit vote" not in html
    assert "confirmVote" not in script
    assert '"/api/creator/vote"' not in script


def test_system_bot_token_cannot_be_connected_as_customer_webhook_bot(monkeypatch):
    import asyncio
    import pytest
    token = "123456:TEST_SYSTEM_BOT_TOKEN_FOR_UNIT_TEST"
    monkeypatch.setattr(main, "SYSTEM_BOT_TOKEN", token)
    with pytest.raises(Exception) as exc:
        asyncio.run(main.connect_bot(
            main.BotConnect(bot_token=token),
            user={"creator_id":"CR-OWNER","telegram_user_id":"123456","is_premium":True},
        ))
    assert getattr(exc.value, "status_code", None) == 409


def test_channel_sync_accepts_numeric_owner_ids_and_rejects_invalid_ids(monkeypatch):
    from app.main import ChannelSyncEvent
    import pytest
    monkeypatch.setattr(main, "EVENT_INGEST_KEY", "creator-test-ingest-key")
    valid = ChannelSyncEvent(
        channel_record_id="CH-TEST-001",
        owner_telegram_user_id="781234569",
        owner_first_name="Channel Owner",
        chat_id="-1001234567890",
        title="Test Channel",
        status="connected",
    )
    assert valid.owner_telegram_user_id == "781234569"
    response = client.post(
        "/api/internal/channels",
        json=valid.model_dump(),
        headers={"X-ZEVIX-INGEST-KEY": "creator-test-ingest-key"},
    )
    assert response.status_code == 200, response.text
    with main.db_conn() as db:
        row = db.execute("SELECT chat_id,title,status FROM creator_channels WHERE channel_record_id=?", ("CH-TEST-001",)).fetchone()
    assert row is not None
    assert row["chat_id"] == "-1001234567890"
    assert row["title"] == "Test Channel"
    assert row["status"] == "connected"
    with pytest.raises(Exception):
        ChannelSyncEvent(
            channel_record_id="CH-TEST-INVALID",
            owner_telegram_user_id="not-a-telegram-id",
            chat_id="-100123",
            title="Invalid",
        )


def test_campaign_visibility_is_owner_scoped_and_live_only(monkeypatch):
    from app.main import CampaignVisibilityUpdate
    from datetime import timedelta
    creator_id = "CR-VISIBILITY-TEST"
    giveaway_id = "GW-VISIBILITY-TEST"
    with main.db_conn() as db:
        db.execute(
            "INSERT OR REPLACE INTO creators(creator_id,telegram_user_id,first_name,created_at) VALUES(?,?,?,?)",
            (creator_id, "781234570", "Visibility Owner", main.utc_now().isoformat()),
        )
        db.execute(
            "INSERT OR REPLACE INTO giveaways(giveaway_id,creator_id,bot_username,channel_username,title,description,prize_label,ends_at,status,created_at,host_telegram_user_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (giveaway_id, creator_id, "zevixvote_bot", "testchannel", "Visibility Campaign", "", "", (main.utc_now()+timedelta(days=1)).isoformat(), "live", main.utc_now().isoformat(), "781234570"),
        )
    original = main.current_user
    main.app.dependency_overrides[original] = lambda: {"creator_id": creator_id, "telegram_user_id": "781234570"}
    try:
        response = client.patch(
            f"/api/creator/giveaways/{giveaway_id}/visibility",
            json={"discoverable": True},
        )
        assert response.status_code == 200, response.text
        assert response.json()["discoverable"] is True
        public = client.get("/api/discovery/giveaways")
        assert any(row["giveaway_id"] == giveaway_id for row in public.json())
    finally:
        main.app.dependency_overrides.pop(original, None)

    # A different verified Creator must not be able to toggle this campaign.
    other_creator = "CR-VISIBILITY-OTHER"
    with main.db_conn() as db:
        db.execute(
            "INSERT OR REPLACE INTO creators(creator_id,telegram_user_id,first_name,created_at) VALUES(?,?,?,?)",
            (other_creator, "781234571", "Other Owner", main.utc_now().isoformat()),
        )
    main.app.dependency_overrides[original] = lambda: {"creator_id": other_creator, "telegram_user_id": "781234571"}
    try:
        denied = client.patch(
            f"/api/creator/giveaways/{giveaway_id}/visibility",
            json={"discoverable": False},
        )
        assert denied.status_code == 404
    finally:
        main.app.dependency_overrides.pop(original, None)



def test_internal_campaign_projection_honors_self_voting_setting(monkeypatch):
    import uuid

    from app.main import CampaignSyncEvent, ParticipantEvent, VoteEvent

    ingest_key = "creator-self-vote-test-key"
    monkeypatch.setattr(main, "EVENT_INGEST_KEY", ingest_key)
    headers = {"X-ZEVIX-INGEST-KEY": ingest_key}
    suffix = uuid.uuid4().hex[:12]
    owner_id = "7812345" + str(int(suffix[:6], 16) % 1000000).zfill(6)
    giveaway_id = f"GW-SELF-{suffix}"

    campaign = CampaignSyncEvent(
        host_telegram_user_id=owner_id,
        host_first_name="Self Vote Owner",
        bot_username="zevixvote_bot",
        title="Self vote campaign",
        allow_self_vote=True,
        multi_vote_enabled=True,
    )
    response = client.post(
        f"/api/internal/giveaways/{giveaway_id}",
        json=campaign.model_dump(),
        headers=headers,
    )
    assert response.status_code == 200, response.text

    participant = ParticipantEvent(
        telegram_user_id=owner_id,
        display_name="Self Vote Owner",
        outcome="pending",
        name_moderation_status="approved",
    )
    response = client.post(
        f"/api/internal/giveaways/{giveaway_id}/participants",
        json=participant.model_dump(),
        headers=headers,
    )
    assert response.status_code == 200, response.text

    vote = VoteEvent(
        event_id=uuid.uuid4().hex,
        candidate_telegram_user_id=owner_id,
        voter_telegram_user_id=owner_id,
        voter_display_name="Self Vote Owner",
    )
    response = client.post(
        f"/api/internal/giveaways/{giveaway_id}/votes",
        json=vote.model_dump(),
        headers=headers,
    )
    assert response.status_code == 200, response.text

    with main.db_conn() as db:
        campaign_row = db.execute(
            "SELECT allow_self_vote FROM giveaways WHERE giveaway_id=?",
            (giveaway_id,),
        ).fetchone()
        vote_row = db.execute(
            "SELECT voter_telegram_user_id FROM giveaway_votes WHERE giveaway_id=?",
            (giveaway_id,),
        ).fetchone()
    assert campaign_row is not None and campaign_row["allow_self_vote"] == 1
    assert vote_row is not None and vote_row["voter_telegram_user_id"] == owner_id


def test_internal_campaign_projection_rejects_self_voting_when_disabled(monkeypatch):
    import uuid

    from app.main import CampaignSyncEvent, ParticipantEvent, VoteEvent

    ingest_key = "creator-self-vote-disabled-test-key"
    monkeypatch.setattr(main, "EVENT_INGEST_KEY", ingest_key)
    headers = {"X-ZEVIX-INGEST-KEY": ingest_key}
    suffix = uuid.uuid4().hex[:12]
    owner_id = "7812345" + str(int(suffix[:6], 16) % 1000000).zfill(6)
    giveaway_id = f"GW-NO-SELF-{suffix}"

    campaign = CampaignSyncEvent(
        host_telegram_user_id=owner_id,
        host_first_name="Self Vote Owner",
        bot_username="zevixvote_bot",
        title="No self vote campaign",
        allow_self_vote=False,
    )
    response = client.post(
        f"/api/internal/giveaways/{giveaway_id}",
        json=campaign.model_dump(),
        headers=headers,
    )
    assert response.status_code == 200, response.text

    participant = ParticipantEvent(
        telegram_user_id=owner_id,
        display_name="Self Vote Owner",
        name_moderation_status="approved",
    )
    response = client.post(
        f"/api/internal/giveaways/{giveaway_id}/participants",
        json=participant.model_dump(),
        headers=headers,
    )
    assert response.status_code == 200, response.text

    vote = VoteEvent(
        event_id=uuid.uuid4().hex,
        candidate_telegram_user_id=owner_id,
        voter_telegram_user_id=owner_id,
    )
    response = client.post(
        f"/api/internal/giveaways/{giveaway_id}/votes",
        json=vote.model_dump(),
        headers=headers,
    )
    assert response.status_code == 400





def test_internal_single_vote_projection_moves_existing_vote_and_rejects_stale_versions(monkeypatch):
    import uuid

    from app.main import CampaignSyncEvent, ParticipantEvent, VoteEvent

    ingest_key = "creator-vote-switch-test-key"
    monkeypatch.setattr(main, "EVENT_INGEST_KEY", ingest_key)
    headers = {"X-ZEVIX-INGEST-KEY": ingest_key}
    suffix = uuid.uuid4().hex[:12]
    owner_id = str(781234500 + int(suffix[:6], 16) % 100000)
    voter_id = str(int(owner_id) + 5)
    first_id = str(int(owner_id) + 1)
    second_id = str(int(owner_id) + 2)
    giveaway_id = f"GW-SWITCH-{suffix}"

    campaign = CampaignSyncEvent(
        host_telegram_user_id=owner_id,
        host_first_name="Switch Owner",
        bot_username="zevixvote_bot",
        title="Single vote switch campaign",
        multi_vote_enabled=False,
        allow_self_vote=False,
    )
    response = client.post(
        f"/api/internal/giveaways/{giveaway_id}",
        json=campaign.model_dump(),
        headers=headers,
    )
    assert response.status_code == 200, response.text

    for telegram_id, name in ((first_id, "First"), (second_id, "Second")):
        participant = ParticipantEvent(
            telegram_user_id=telegram_id,
            display_name=name,
            outcome="pending",
            name_moderation_status="approved",
        )
        response = client.post(
            f"/api/internal/giveaways/{giveaway_id}/participants",
            json=participant.model_dump(),
            headers=headers,
        )
        assert response.status_code == 200, response.text

    first_vote = VoteEvent(
        event_id=f"vote-{suffix}:v1",
        vote_version=1,
        candidate_telegram_user_id=first_id,
        voter_telegram_user_id=voter_id,
        voter_display_name="Switch Voter",
    )
    response = client.post(
        f"/api/internal/giveaways/{giveaway_id}/votes",
        json=first_vote.model_dump(),
        headers=headers,
    )
    assert response.status_code == 200, response.text

    second_vote = VoteEvent(
        event_id=f"vote-{suffix}:v2",
        vote_version=2,
        candidate_telegram_user_id=second_id,
        voter_telegram_user_id=voter_id,
        voter_display_name="Switch Voter",
    )
    response = client.post(
        f"/api/internal/giveaways/{giveaway_id}/votes",
        json=second_vote.model_dump(),
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["vote_switched"] is True

    delayed_old_event = VoteEvent(
        event_id=f"vote-{suffix}:delayed-v1",
        vote_version=1,
        candidate_telegram_user_id=first_id,
        voter_telegram_user_id=voter_id,
        voter_display_name="Switch Voter",
    )
    stale_response = client.post(
        f"/api/internal/giveaways/{giveaway_id}/votes",
        json=delayed_old_event.model_dump(),
        headers=headers,
    )
    assert stale_response.status_code == 200, stale_response.text
    assert stale_response.json()["stale"] is True

    retry_response = client.post(
        f"/api/internal/giveaways/{giveaway_id}/votes",
        json=second_vote.model_dump(),
        headers=headers,
    )
    assert retry_response.status_code == 200, retry_response.text
    assert retry_response.json()["duplicate_event"] is True

    with main.db_conn() as db:
        rows = db.execute(
            "SELECT candidate_telegram_user_id,event_id,vote_version FROM giveaway_votes WHERE giveaway_id=?",
            (giveaway_id,),
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["candidate_telegram_user_id"] == second_id
    assert rows[0]["event_id"] == f"vote-{suffix}:v2"
    assert rows[0]["vote_version"] == 2
