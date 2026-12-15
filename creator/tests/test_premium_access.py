import hashlib
import hmac
import json
import time
import uuid
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from app import main

client = TestClient(main.app)
TEST_SYSTEM_TOKEN = "zevix-test-system-token"


def make_init_data(user_id: int, photo_url: str | None = None) -> str:
    user = {"id": user_id, "first_name": "Zevix Tester", "username": f"tester{user_id}"}
    if photo_url:
        user["photo_url"] = photo_url
    fields = {
        "auth_date": str(int(time.time())),
        "query_id": f"AAQuery{user_id}",
        "user": json.dumps(user, separators=(",", ":")),
    }
    check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", TEST_SYSTEM_TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def login_as(monkeypatch, user_id: int, photo_url: str | None = None) -> tuple[str, dict]:
    """Legacy helper name: resolve by signed Telegram ID, without creating a login session."""
    monkeypatch.setattr(main, "SYSTEM_BOT_TOKEN", TEST_SYSTEM_TOKEN)
    init_data = make_init_data(user_id, photo_url)
    response = client.get("/api/identity", headers={"X-Telegram-InitData": init_data})
    assert response.status_code == 200, response.text
    return init_data, response.json()


def test_profile_endpoint_returns_telegram_account_and_photo(monkeypatch):
    token, creator = login_as(monkeypatch, 772001, "https://t.me/i/userpic/320/test.jpg")
    response = client.get("/api/creator/profile", headers={"X-Telegram-InitData": token})
    assert response.status_code == 200
    profile = response.json()
    assert profile["creator_id"] == creator["creator_id"]
    assert profile["telegram_user_id"] == "772001"
    assert profile["username"] == "tester772001"
    assert profile["profile_photo_url"] == "https://t.me/i/userpic/320/test.jpg"
    assert profile["identity_source"] == "verified_telegram_numeric_id"
    assert profile["zevix_login_session_created"] is False
    assert profile["is_premium"] is False


def test_free_user_cannot_access_bot_management_or_connect_bot(monkeypatch):
    token, _ = login_as(monkeypatch, 772002)
    headers = {"X-Telegram-InitData": token}
    get_bot = client.get("/api/creator/bot", headers=headers)
    connect = client.post(
        "/api/creator/bots/connect",
        json={"bot_token": "123456789012345678901234567890123456789"},
        headers=headers,
    )
    assert get_bot.status_code == 403
    assert connect.status_code == 403
    assert "Premium" in connect.json()["detail"]


def test_free_user_cannot_publish_campaign_or_enable_premium_modules(monkeypatch):
    token, _ = login_as(monkeypatch, 772003)
    headers = {"X-Telegram-InitData": token}
    campaign = client.post(
        "/api/creator/giveaways",
        json={
            "bot_username": "@testbot",
            "channel_username": "@testchannel",
            "title": "Sample test campaign",
            "ends_at": "2099-01-01T00:00:00+00:00",
        },
        headers=headers,
    )
    modules = client.put(
        "/api/creator/modules",
        json={"modules": {"multi_channel": True, "custom_cards": True}},
        headers=headers,
    )
    assert campaign.status_code == 403
    assert modules.status_code == 403


def test_premium_user_sees_bot_endpoint_after_owner_grant(monkeypatch):
    token, creator = login_as(monkeypatch, 772004)
    from datetime import timedelta
    premium_until = (main.utc_now() + timedelta(days=30)).isoformat()
    with main.db_conn() as db:
        db.execute("UPDATE creators SET premium_until=?,premium_source='bot' WHERE telegram_user_id=?", (premium_until, "772004"))
    # A fresh Telegram auth response reflects the current entitlement.
    token, creator = login_as(monkeypatch, 772004)
    assert creator["is_premium"] is True
    response = client.get("/api/creator/bot", headers={"X-Telegram-InitData": token})
    assert response.status_code == 200
    assert response.json() is None


def test_free_overview_does_not_expose_connected_bot_identity(monkeypatch):
    token, _ = login_as(monkeypatch, 772005)
    response = client.get("/api/creator/overview", headers={"X-Telegram-InitData": token})
    assert response.status_code == 200
    assert response.json()["bot"] is None


def make_giveaway_for_participant(creator_id: str, giveaway_id: str, visibility: str = "unknown") -> None:
    with main.db_conn() as db:
        db.execute(
            "INSERT INTO giveaways(giveaway_id,creator_id,bot_username,channel_username,title,description,prize_label,ends_at,status,participant_count,discoverable,created_at,voting_visibility) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (giveaway_id, creator_id, "sample_vote_bot", "sample_vote_channel", "Sample voting giveaway", "Test campaign", "Sample prize", "2099-01-01T00:00:00+00:00", "live", 2, 0, main.utc_now().isoformat(), visibility),
        )


def test_participation_history_is_private_and_shows_named_voters(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    token, creator = login_as(monkeypatch, user_id)
    monkeypatch.setattr(main, "EVENT_INGEST_KEY", "test-ingest-secret")
    giveaway_id = "GW-TEST-VOTE-" + uuid.uuid4().hex[:12].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    ingest_headers = {"X-ZEVIX-INGEST-KEY": "test-ingest-secret"}
    participant = client.post(
        f"/api/internal/giveaways/{giveaway_id}/participants",
        headers=ingest_headers,
        json={
            "telegram_user_id": str(user_id),
            "display_name": "Zevix Tester",
            "username": f"tester{user_id}",
            "profile_photo_url": "https://t.me/i/userpic/320/participant.jpg",
            "outcome": "won",
            "eligible_voter_count": 10,
        },
    )
    assert participant.status_code == 200, participant.text
    approved_voter = client.post(
        f"/api/internal/giveaways/{giveaway_id}/participants",
        headers=ingest_headers,
        json={"telegram_user_id": str(user_id + 1), "display_name": "Voter One", "username": "voter_one", "name_moderation_status": "approved"},
    )
    assert approved_voter.status_code == 200, approved_voter.text
    vote = client.post(
        f"/api/internal/giveaways/{giveaway_id}/votes",
        headers=ingest_headers,
        json={
            "candidate_telegram_user_id": str(user_id),
            "voter_telegram_user_id": str(user_id + 1),
            "voter_display_name": "Voter One",
            "voter_username": "voter_one",
            "voter_profile_photo_url": "https://t.me/i/userpic/320/voter.jpg",
        },
    )
    assert vote.status_code == 200, vote.text
    # A repeat/update for the same voter in the same single-choice giveaway must not inflate totals.
    repeat_vote = client.post(
        f"/api/internal/giveaways/{giveaway_id}/votes",
        headers=ingest_headers,
        json={
            "candidate_telegram_user_id": str(user_id),
            "voter_telegram_user_id": str(user_id + 1),
            "voter_display_name": "Voter One Updated",
            "voter_username": "voter_one",
        },
    )
    assert repeat_vote.status_code == 200
    assert repeat_vote.json()["votes_received"] == 1

    headers = {"X-Telegram-InitData": token}
    history = client.get("/api/creator/participations", headers=headers)
    assert history.status_code == 200
    payload = history.json()
    assert payload["stats"]["participated"] == 1
    assert payload["stats"]["wins"] == 1
    assert payload["stats"]["votes_received"] == 1
    assert payload["items"][0]["giveaway_id"] == giveaway_id
    assert payload["items"][0]["display_name"] == "Zevix Tester"
    assert payload["items"][0]["participant_id"]
    assert payload["items"][0]["name_moderation_status"] == "pending"
    assert payload["items"][0]["not_voted_count"] == 9

    voters = client.get(f"/api/creator/participations/{giveaway_id}/votes", headers=headers)
    assert voters.status_code == 200
    assert voters.json()["voters"][0]["voter_display_name"] == "Voter One Updated"
    assert voters.json()["voters"][0]["voter_telegram_user_id"] == str(user_id + 1)
    assert voters.json()["not_voted_count"] == 9

    other_token, _ = login_as(monkeypatch, user_id + 2)
    denied = client.get(
        f"/api/creator/participations/{giveaway_id}/votes",
        headers={"X-Telegram-InitData": other_token},
    )
    assert denied.status_code == 404


def test_rejected_and_pending_voter_names_are_hidden_but_votes_remain_counted(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    token, creator = login_as(monkeypatch, user_id)
    monkeypatch.setattr(main, "EVENT_INGEST_KEY", "test-ingest-secret")
    giveaway_id = "GW-TEST-MOD-NAME-" + uuid.uuid4().hex[:10].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    ingest_headers = {"X-ZEVIX-INGEST-KEY": "test-ingest-secret"}
    client.post(
        f"/api/internal/giveaways/{giveaway_id}/participants", headers=ingest_headers,
        json={"telegram_user_id": str(user_id), "display_name": "Candidate", "name_moderation_status": "approved"},
    )
    rejected_id = user_id + 10
    pending_id = user_id + 11
    for voter_id, name, moderation in [
        (rejected_id, "Rejected display name", "rejected"),
        (pending_id, "Pending review name", "manual_review"),
    ]:
        response = client.post(
            f"/api/internal/giveaways/{giveaway_id}/participants", headers=ingest_headers,
            json={"telegram_user_id": str(voter_id), "display_name": name, "name_moderation_status": moderation},
        )
        assert response.status_code == 200
        vote = client.post(
            f"/api/internal/giveaways/{giveaway_id}/votes", headers=ingest_headers,
            json={"candidate_telegram_user_id": str(user_id), "voter_telegram_user_id": str(voter_id), "voter_display_name": name},
        )
        assert vote.status_code == 200

    headers = {"X-Telegram-InitData": token}
    details = client.get(f"/api/creator/participations/{giveaway_id}/votes", headers=headers)
    assert details.status_code == 200
    payload = details.json()
    assert payload["votes_received"] == 2
    assert payload["anonymous_votes"] == 0
    assert payload["hidden_voter_count"] == 2
    assert payload["voters"] == []

    # An explicit trusted-worker approval makes only that user's voter identity visible.
    approved = client.post(
        f"/api/internal/giveaways/{giveaway_id}/participants", headers=ingest_headers,
        json={"telegram_user_id": str(pending_id), "display_name": "Approved name", "name_moderation_status": "approved"},
    )
    assert approved.status_code == 200
    details = client.get(f"/api/creator/participations/{giveaway_id}/votes", headers=headers)
    assert details.status_code == 200
    assert details.json()["votes_received"] == 2
    assert details.json()["hidden_voter_count"] == 1
    assert [row["voter_telegram_user_id"] for row in details.json()["voters"]] == [str(pending_id)]


def test_anonymous_vote_does_not_expose_voter_identity(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    token, creator = login_as(monkeypatch, user_id)
    monkeypatch.setattr(main, "EVENT_INGEST_KEY", "test-ingest-secret")
    giveaway_id = "GW-TEST-ANON-" + uuid.uuid4().hex[:12].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    headers = {"X-ZEVIX-INGEST-KEY": "test-ingest-secret"}
    client.post(
        f"/api/internal/giveaways/{giveaway_id}/participants",
        headers=headers,
        json={"telegram_user_id": str(user_id), "display_name": "Participant", "eligible_voter_count": 4},
    )
    response = client.post(
        f"/api/internal/giveaways/{giveaway_id}/votes",
        headers=headers,
        json={"candidate_telegram_user_id": str(user_id), "is_anonymous": True, "voter_telegram_user_id": "123456"},
    )
    assert response.status_code == 200
    details = client.get(
        f"/api/creator/participations/{giveaway_id}/votes",
        headers={"X-Telegram-InitData": token},
    )
    assert details.status_code == 200
    assert details.json()["anonymous_votes"] == 1
    assert details.json()["voters"] == []
    assert details.json()["voter_identity_available"] is False


def test_vote_ingestion_requires_private_internal_key(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    token, creator = login_as(monkeypatch, user_id)
    monkeypatch.setattr(main, "EVENT_INGEST_KEY", "test-ingest-secret")
    giveaway_id = "GW-TEST-INGEST-" + uuid.uuid4().hex[:12].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    response = client.post(
        f"/api/internal/giveaways/{giveaway_id}/participants",
        json={"telegram_user_id": str(user_id), "display_name": "Participant"},
    )
    assert response.status_code == 401


def test_free_creator_can_open_own_winner_report(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    token, creator = login_as(monkeypatch, user_id)
    giveaway_id = "GW-REPORT-" + uuid.uuid4().hex[:10].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    with main.db_conn() as db:
        db.execute(
            "INSERT INTO giveaway_participants(participant_id,giveaway_id,telegram_user_id,display_name,username,outcome,joined_at) VALUES(?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), giveaway_id, str(user_id), "Winner One", "winner_one", "won", main.utc_now().isoformat()),
        )
        db.execute(
            "INSERT INTO giveaway_votes(vote_id,giveaway_id,candidate_telegram_user_id,voter_telegram_user_id,voter_display_name,voter_visible,is_anonymous,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), giveaway_id, str(user_id), str(user_id + 1), "Voter Two", 1, 0, main.utc_now().isoformat()),
        )
    response = client.get(
        f"/api/creator/giveaways/{giveaway_id}/report",
        headers={"X-Telegram-InitData": token},
    )
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["total_votes"] == 1
    assert report["winner_count"] == 1
    assert report["winners"][0]["display_name"] == "Winner One"
    assert report["winners"][0]["telegram_user_id"] == str(user_id)


def test_public_winner_report_is_visible_to_free_users_without_full_ids(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    _, creator = login_as(monkeypatch, user_id)
    giveaway_id = "GW-PUBLIC-REPORT-" + uuid.uuid4().hex[:8].upper()
    with main.db_conn() as db:
        db.execute(
            "INSERT INTO giveaways(giveaway_id,creator_id,bot_username,channel_username,title,description,prize_label,ends_at,status,participant_count,discoverable,created_at,voting_visibility) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (giveaway_id, creator["creator_id"], "public_bot", "public_channel", "Public result", "desc", "Prize", "2000-01-01T00:00:00+00:00", "ended", 1, 1, main.utc_now().isoformat(), "named"),
        )
        db.execute(
            "INSERT INTO giveaway_participants(participant_id,giveaway_id,telegram_user_id,display_name,username,outcome,joined_at) VALUES(?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), giveaway_id, str(user_id), "Public Winner", "public_winner", "won", main.utc_now().isoformat()),
        )
    response = client.get(f"/api/discovery/giveaways/{giveaway_id}/report")
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["winner_count"] == 1
    assert report["winners"][0]["display_name"] == "Public Winner"
    assert "telegram_user_id" not in report["winners"][0]
    assert "creator_id" not in report["giveaway"]


def test_private_giveaway_report_is_not_public(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    _, creator = login_as(monkeypatch, user_id)
    giveaway_id = "GW-PRIVATE-REPORT-" + uuid.uuid4().hex[:8].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    response = client.get(f"/api/discovery/giveaways/{giveaway_id}/report")
    assert response.status_code == 404


def test_translation_endpoint_fails_clearly_when_no_provider_is_configured(monkeypatch):
    english = client.post("/api/translate", json={"target_language": "en", "texts": ["Winner report"]})
    assert english.status_code == 200
    assert english.json()["translations"] == ["Winner report"]
    monkeypatch.setattr(main, "TRANSLATION_API_URL", "")
    translated = client.post("/api/translate", json={"target_language": "hi", "texts": ["Winner report"]})
    assert translated.status_code == 503
    assert "LibreTranslate" in translated.json()["detail"]


def test_translation_endpoint_uses_configured_libretranslate_batch(monkeypatch):
    calls = []
    class FakeResponse:
        def raise_for_status(self):
            return None
        def json(self):
            return {"translatedText": ["Informe del ganador", "Votantes"]}
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, json):
            calls.append((url, json))
            return FakeResponse()
    monkeypatch.setattr(main, "TRANSLATION_API_URL", "http://translator.test")
    monkeypatch.setattr(main.httpx, "AsyncClient", FakeClient)
    nonce = uuid.uuid4().hex
    texts = [f"Unique winner report text {nonce}", f"Unique voter list text {nonce}"]
    translated = client.post("/api/translate", json={"target_language": "es", "texts": texts})
    assert translated.status_code == 200, translated.text
    assert translated.json()["translations"] == ["Informe del ganador", "Votantes"]
    assert translated.json()["provider"] == "libretranslate"
    assert calls and calls[0][1]["source"] == "en" and calls[0][1]["target"] == "es"




def test_language_list_uses_only_targets_advertised_by_libretranslate(monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            return None
        def json(self):
            return [
                {"code": "en", "name": "English", "targets": ["es", "hi"]},
                {"code": "es", "name": "Spanish", "targets": ["en"]},
                {"code": "hi", "name": "Hindi", "targets": ["en"]},
                {"code": "zz", "name": "Unsupported", "targets": []},
            ]
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url):
            assert url.endswith('/languages')
            return FakeResponse()
    monkeypatch.setattr(main, "TRANSLATION_API_URL", "http://translator.test")
    monkeypatch.setattr(main.httpx, "AsyncClient", FakeClient)
    result = client.get('/api/translate/languages')
    assert result.status_code == 200
    payload = result.json()
    assert payload['available'] is True
    assert {item['code'] for item in payload['languages']} == {'en', 'es', 'hi'}

def test_command_configuration_sets_public_and_owner_slash_menus(monkeypatch):
    import asyncio

    calls = []
    async def fake_telegram_api(token, method, payload):
        calls.append((token, method, payload))
        return {"ok": True, "result": True}

    monkeypatch.setattr(main, "telegram_api", fake_telegram_api)
    monkeypatch.setattr(main, "PUBLIC_BASE_URL", "https://creator.example")
    result = asyncio.run(main.configure_bot_commands("fake-bot-token", "772099", "bot-record-1", "secret-token"))
    assert result == {"commands_synced": True, "webhook_configured": True}
    menu_calls = [call for call in calls if call[1] == "setMyCommands"]
    assert len(menu_calls) == 6
    private_menu = menu_calls[0][2]
    group_menu = menu_calls[1][2]
    owner_menu = menu_calls[2][2]
    assert {item["command"] for item in private_menu["commands"]} >= {"start", "help", "commands", "settings", "results", "winners"}
    assert group_menu["scope"] == {"type": "all_group_chats"}
    assert {item["command"] for item in owner_menu["commands"]} >= {"newgiveaway", "mygiveaways", "participants", "endgiveaway"}
    assert owner_menu["scope"] == {"type": "chat", "chat_id": 772099}
    assert calls[-1][1] == "setWebhook"
    assert calls[-1][2]["url"] == "https://creator.example/api/telegram/webhook/bot-record-1"


def test_non_premium_winner_report_not_locked_by_premium_modules(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    token, creator = login_as(monkeypatch, user_id)
    giveaway_id = "GW-FREE-RESULT-" + uuid.uuid4().hex[:8].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    with main.db_conn() as db:
        db.execute(
            "INSERT INTO giveaway_participants(participant_id,giveaway_id,telegram_user_id,display_name,outcome,joined_at) VALUES(?,?,?,?,?,?)",
            (str(uuid.uuid4()), giveaway_id, str(user_id), "Free Plan Winner", "won", main.utc_now().isoformat()),
        )
    result = client.get(f"/api/creator/giveaways/{giveaway_id}/report", headers={"X-Telegram-InitData": token})
    assert result.status_code == 200
    assert result.json()["winner_count"] == 1


def test_commands_handler_lists_public_and_owner_commands(monkeypatch):
    import asyncio
    sent = []
    async def fake_send(token, chat_id, text, reply_markup=None):
        sent.append((chat_id, text))
    monkeypatch.setattr(main, "send_bot_message", fake_send)
    bot_row = {"owner_telegram_user_id": "772111", "creator_id": "CREATOR-1"}
    message = {"text": "/commands", "chat": {"id": 772111, "type": "private"}, "from": {"id": 772111}}
    asyncio.run(main.handle_bot_command(bot_row, message, "test-token"))
    assert len(sent) == 1
    assert "/results" in sent[0][1]
    assert "/newgiveaway" in sent[0][1]
    assert "/participants" in sent[0][1]


def test_identity_resolution_creates_no_zevix_login_session(monkeypatch):
    init_data, identity = login_as(monkeypatch, 772250)
    assert identity["telegram_user_id"] == "772250"
    assert identity["zevix_login_session_created"] is False
    with main.db_conn() as db:
        names = {row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "sessions" not in names
    # The same signed Telegram ID resolves to the same persistent Creator ID on another request.
    again = client.get("/api/identity", headers={"X-Telegram-InitData": init_data})
    assert again.status_code == 200
    assert again.json()["creator_id"] == identity["creator_id"]


def test_old_bearer_token_does_not_authenticate_without_telegram_initdata(monkeypatch):
    monkeypatch.setattr(main, "SYSTEM_BOT_TOKEN", TEST_SYSTEM_TOKEN)
    response = client.get("/api/creator/profile", headers={"Authorization": "Bearer legacy-session-token"})
    assert response.status_code == 401


def test_legacy_logout_endpoint_is_not_present():
    response = client.post("/api/auth/logout")
    assert response.status_code == 404



def test_creator_owner_api_does_not_create_a_second_premium_entitlement(monkeypatch):
    monkeypatch.setattr(main, "MASTER_OWNER_TG_ID", "773001")
    owner_token, _ = login_as(monkeypatch, 773001)
    login_as(monkeypatch, 773002)

    response = client.post(
        "/api/master/premium/grant",
        headers={"X-Telegram-InitData": owner_token},
        json={"telegram_user_id": "773002", "days": 45},
    )
    assert response.status_code == 409
    assert "Telegram Bot Premium service" in response.json()["detail"]

    target_profile = client.get("/api/identity", headers={"X-Telegram-InitData": make_init_data(773002)})
    assert target_profile.status_code == 200
    assert target_profile.json()["is_premium"] is False


def test_non_owner_cannot_grant_premium(monkeypatch):
    monkeypatch.setattr(main, "MASTER_OWNER_TG_ID", "773101")
    token, _ = login_as(monkeypatch, 773102)
    login_as(monkeypatch, 773103)
    response = client.post(
        "/api/master/premium/grant",
        headers={"X-Telegram-InitData": token},
        json={"telegram_user_id": "773103", "days": 30},
    )
    assert response.status_code == 403


def test_master_owner_can_list_synced_channels(monkeypatch):
    monkeypatch.setattr(main, "MASTER_OWNER_TG_ID", "773201")
    token, creator = login_as(monkeypatch, 773201)
    created_at = main.utc_now().isoformat()
    with main.db_conn() as db:
        db.execute(
            "INSERT INTO creator_channels(channel_record_id,creator_id,chat_id,username,title,chat_type,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            ("channel-test-773201", creator["creator_id"], "-10090001", "zevix_test", "ZEVIX Test Channel", "channel", "connected", created_at, created_at),
        )
    response = client.get("/api/master/channels", headers={"X-Telegram-InitData": token})
    assert response.status_code == 200
    assert response.json()[0]["chat_id"] == "-10090001"
    assert response.json()[0]["title"] == "ZEVIX Test Channel"



def test_internal_tracked_chat_events_are_projected_and_owner_can_view_permissions(monkeypatch):
    monkeypatch.setattr(main, "EVENT_INGEST_KEY", "test-tracked-chat-ingest-key")
    monkeypatch.setattr(main, "MASTER_OWNER_TG_ID", "773301")
    owner_token, _ = login_as(monkeypatch, 773301)

    event = {
        "chat_id": "-100773301",
        "chat_type": "supergroup",
        "title": "ZEVIX Observed Group",
        "username": "zevix_observed",
        "bot_status": "administrator",
        "bot_is_present": True,
        "bot_is_admin": True,
        "member_count": 345,
        "permissions": {"can_manage_chat": True, "can_restrict_members": True},
        "last_observed_at": main.utc_now().isoformat(),
        "last_actor_telegram_user_id": "773302",
    }
    ingest = client.post(
        "/api/internal/tracked-chats",
        headers={"X-ZEVIX-INGEST-KEY": "test-tracked-chat-ingest-key"},
        json=event,
    )
    assert ingest.status_code == 200, ingest.text

    response = client.get(
        "/api/master/chats",
        headers={"X-Telegram-InitData": owner_token},
    )
    assert response.status_code == 200, response.text
    chat = next(row for row in response.json() if row["chat_id"] == "-100773301")
    assert chat["title"] == "ZEVIX Observed Group"
    assert chat["member_count"] == 345
    assert chat["bot_is_admin"] is True
    assert chat["permissions"]["can_restrict_members"] is True


def test_non_owner_cannot_read_observed_chat_inventory(monkeypatch):
    monkeypatch.setattr(main, "MASTER_OWNER_TG_ID", "773311")
    token, _ = login_as(monkeypatch, 773312)
    response = client.get("/api/master/chats", headers={"X-Telegram-InitData": token})
    assert response.status_code == 403


def test_owner_can_search_revoke_premium_and_suspend_restore_creator_access(monkeypatch):
    monkeypatch.setattr(main, "MASTER_OWNER_TG_ID", "774001")
    owner_token, _ = login_as(monkeypatch, 774001)
    target_token, target = login_as(monkeypatch, 774002)
    owner_headers = {"X-Telegram-InitData": owner_token}
    target_headers = {"X-Telegram-InitData": target_token}

    found = client.get("/api/master/users?q=774002", headers=owner_headers)
    assert found.status_code == 200, found.text
    assert any(row["telegram_user_id"] == "774002" for row in found.json())

    grant = client.post(
        "/api/master/premium/grant",
        headers=owner_headers,
        json={"telegram_user_id": "774002", "days": 45},
    )
    assert grant.status_code == 409, grant.text
    revoke = client.post(
        "/api/master/premium/revoke",
        headers=owner_headers,
        json={"telegram_user_id": "774002"},
    )
    assert revoke.status_code == 409, revoke.text
    assert client.get("/api/identity", headers=target_headers).json()["is_premium"] is False

    suspend = client.post(
        "/api/master/users/774002/suspend",
        headers=owner_headers,
        json={"days": 0, "reason": "policy_abuse"},
    )
    assert suspend.status_code == 200, suspend.text
    blocked = client.get("/api/identity", headers=target_headers)
    assert blocked.status_code == 403

    restore = client.post("/api/master/users/774002/restore", headers=owner_headers)
    assert restore.status_code == 200, restore.text
    assert client.get("/api/identity", headers=target_headers).status_code == 200


def test_non_owner_cannot_search_or_suspend_creator_accounts(monkeypatch):
    monkeypatch.setattr(main, "MASTER_OWNER_TG_ID", "774101")
    token, _ = login_as(monkeypatch, 774102)
    login_as(monkeypatch, 774103)
    headers = {"X-Telegram-InitData": token}

    listing = client.get("/api/master/users?q=774103", headers=headers)
    suspend = client.post(
        "/api/master/users/774103/suspend",
        headers=headers,
        json={"days": 30, "reason": "abuse"},
    )
    assert listing.status_code == 403
    assert suspend.status_code == 403


def test_participation_standings_report_exact_rank_and_podium_gaps(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    token, creator = login_as(monkeypatch, user_id)
    giveaway_id = "GW-STANDINGS-" + uuid.uuid4().hex[:10].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    now = main.utc_now().isoformat()

    participants = [
        ("standing-self", str(user_id), "Self Candidate", 5),
        ("standing-second", str(user_id + 1), "Second Candidate", 8),
        ("standing-first", str(user_id + 2), "First Candidate", 12),
    ]
    with main.db_conn() as db:
        for participant_id, telegram_id, name, count in participants:
            db.execute(
                "INSERT INTO giveaway_participants(participant_id,giveaway_id,telegram_user_id,display_name,outcome,joined_at,name_moderation_status) "
                "VALUES(?,?,?,?,?,?,?)",
                (participant_id, giveaway_id, telegram_id, name, "pending", now, "approved"),
            )
            for index in range(count):
                db.execute(
                    "INSERT INTO giveaway_votes(vote_id,giveaway_id,candidate_telegram_user_id,voter_telegram_user_id,created_at,multi_vote_enabled) "
                    "VALUES(?,?,?,?,?,1)",
                    (f"{participant_id}-vote-{index}", giveaway_id, telegram_id, str(user_id + 100 + index), now),
                )

    response = client.get("/api/creator/participations", headers={"X-Telegram-InitData": token})
    assert response.status_code == 200, response.text
    self_entry = next(row for row in response.json()["items"] if row["giveaway_id"] == giveaway_id)
    standing = self_entry["standing"]
    assert standing["rank"] == 3
    assert standing["votes_received"] == 5
    assert standing["votes_behind_first"] == 7
    assert standing["votes_behind_second"] == 3
    assert standing["votes_behind_third"] == 0


def test_my_votes_and_inbox_are_persisted_and_user_scoped(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    token, creator = login_as(monkeypatch, user_id)
    giveaway_id = "GW-MY-VOTES-" + uuid.uuid4().hex[:10].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    now = main.utc_now().isoformat()
    with main.db_conn() as db:
        db.execute(
            "INSERT INTO giveaway_participants(participant_id,giveaway_id,telegram_user_id,display_name,outcome,joined_at,name_moderation_status) "
            "VALUES(?,?,?,?,?,?,?)",
            ("candidate-row", giveaway_id, str(user_id + 1), "Approved Candidate", "pending", now, "approved"),
        )
        db.execute(
            "INSERT INTO giveaway_votes(vote_id,giveaway_id,candidate_telegram_user_id,voter_telegram_user_id,created_at,multi_vote_enabled) "
            "VALUES(?,?,?,?,?,1)",
            ("my-vote-row", giveaway_id, str(user_id + 1), str(user_id), now),
        )
        db.execute(
            "INSERT INTO notifications(notification_id,creator_id,telegram_user_id,kind,title,message,giveaway_id,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("inbox-row", creator["creator_id"], str(user_id), "system", "Update", "A saved notification.", giveaway_id, now),
        )

    headers = {"X-Telegram-InitData": token}
    votes = client.get("/api/creator/my-votes", headers=headers)
    assert votes.status_code == 200, votes.text
    assert votes.json()["items"][0]["candidate_display_name"] == "Approved Candidate"

    inbox = client.get("/api/creator/inbox", headers=headers)
    assert inbox.status_code == 200, inbox.text
    assert inbox.json()["unread_count"] == 1
    read = client.post("/api/creator/inbox/inbox-row/read", headers=headers)
    assert read.status_code == 200, read.text
    after_read = client.get("/api/creator/inbox", headers=headers)
    assert after_read.json()["unread_count"] == 0


def test_tied_standings_preserve_competition_rank_and_exact_vote_gaps(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    token, creator = login_as(monkeypatch, user_id)
    giveaway_id = "GW-STANDING-TIE-" + uuid.uuid4().hex[:10].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    now = main.utc_now().isoformat()
    # The current user is tied for second; the next distinct score is fourth.
    candidates = [
        ("tie-first", str(user_id + 1), 11),
        ("tie-self", str(user_id), 7),
        ("tie-peer", str(user_id + 2), 7),
        ("tie-fourth", str(user_id + 3), 2),
    ]
    with main.db_conn() as db:
        for participant_id, telegram_id, score in candidates:
            db.execute(
                "INSERT INTO giveaway_participants(participant_id,giveaway_id,telegram_user_id,display_name,outcome,joined_at,name_moderation_status) "
                "VALUES(?,?,?,?,?,?,?)",
                (participant_id, giveaway_id, telegram_id, participant_id, "pending", now, "approved"),
            )
            for index in range(score):
                db.execute(
                    "INSERT INTO giveaway_votes(vote_id,giveaway_id,candidate_telegram_user_id,voter_telegram_user_id,created_at,multi_vote_enabled) "
                    "VALUES(?,?,?,?,?,1)",
                    (f"{participant_id}-tie-vote-{index}", giveaway_id, telegram_id, str(user_id + 200 + index), now),
                )

    response = client.get("/api/creator/participations", headers={"X-Telegram-InitData": token})
    assert response.status_code == 200, response.text
    entry = next(row for row in response.json()["items"] if row["giveaway_id"] == giveaway_id)
    standing = entry["standing"]
    assert standing["rank"] == 2
    assert standing["rank_label"] == "Tied for 2"
    assert standing["tie_count"] == 2
    assert standing["votes_behind_first"] == 4
    assert standing["votes_behind_second"] == 0
    assert standing["votes_behind_third"] == 0


def test_theme_preference_is_saved_and_returned_from_verified_identity(monkeypatch):
    token, user = login_as(monkeypatch, 774501)
    headers = {"X-Telegram-InitData": token}
    saved = client.put(
        "/api/creator/preferences",
        headers=headers,
        json={"theme": "dusk"},
    )
    assert saved.status_code == 200
    assert saved.json()["theme"] == "dusk"
    refreshed = client.get("/api/identity", headers=headers)
    assert refreshed.status_code == 200
    assert refreshed.json()["theme_preference"] == "dusk"


def test_public_giveaway_preview_only_returns_live_discoverable_giveaways(monkeypatch):
    token, creator = login_as(monkeypatch, 774601)
    giveaway_id = "GW-PUBLIC-PREVIEW-" + uuid.uuid4().hex[:10].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    with main.db_conn() as db:
        db.execute("UPDATE giveaways SET discoverable=1 WHERE giveaway_id=?", (giveaway_id,))
    preview = client.get(f"/api/discovery/giveaways/{giveaway_id}")
    assert preview.status_code == 200
    assert preview.json()["giveaway_id"] == giveaway_id
    with main.db_conn() as db:
        db.execute("UPDATE giveaways SET discoverable=0 WHERE giveaway_id=?", (giveaway_id,))
    private = client.get(f"/api/discovery/giveaways/{giveaway_id}")
    assert private.status_code == 404


def test_bot_premium_projection_is_the_shared_mini_app_entitlement(monkeypatch):
    user_id = 779001
    token, _ = login_as(monkeypatch, user_id)
    monkeypatch.setattr(main, "EVENT_INGEST_KEY", "test-premium-projection-key")
    expiry = (main.utc_now() + __import__("datetime").timedelta(days=21)).isoformat()
    headers = {"X-ZEVIX-INGEST-KEY": "test-premium-projection-key"}

    granted = client.post(
        f"/api/internal/users/{user_id}/premium",
        headers=headers,
        json={
            "telegram_user_id": str(user_id),
            "premium_until": expiry,
            "first_name": "Premium Tester",
            "username": f"tester{user_id}",
        },
    )
    assert granted.status_code == 200, granted.text
    fresh = client.get("/api/identity", headers={"X-Telegram-InitData": make_init_data(user_id)})
    assert fresh.status_code == 200
    assert fresh.json()["is_premium"] is True

    revoked = client.post(
        f"/api/internal/users/{user_id}/premium",
        headers=headers,
        json={
            "telegram_user_id": str(user_id),
            "premium_until": None,
            "first_name": "Premium Tester",
            "username": f"tester{user_id}",
        },
    )
    assert revoked.status_code == 200, revoked.text
    fresh = client.get("/api/identity", headers={"X-Telegram-InitData": make_init_data(user_id)})
    assert fresh.status_code == 200
    assert fresh.json()["is_premium"] is False


def test_public_discovery_includes_manual_end_and_returns_safe_telegram_links(monkeypatch):
    _, creator = login_as(monkeypatch, 779101)
    giveaway_id = "GW-MANUAL-PUBLIC-" + uuid.uuid4().hex[:10].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    with main.db_conn() as db:
        db.execute(
            "UPDATE giveaways SET discoverable=1,ends_at='',max_winners=4 WHERE giveaway_id=?",
            (giveaway_id,),
        )
    preview = client.get(f"/api/discovery/giveaways/{giveaway_id}")
    assert preview.status_code == 200, preview.text
    item = preview.json()
    assert item["join_url"] == f"https://t.me/sample_vote_bot?start={giveaway_id}"
    assert item["channel_url"] == "https://t.me/sample_vote_channel"
    assert item["max_winners"] == 4
    listing = client.get("/api/discovery/giveaways")
    assert listing.status_code == 200
    assert any(row["giveaway_id"] == giveaway_id for row in listing.json())


def test_authoritative_vote_snapshots_override_raw_vote_count_and_ignore_stale_versions(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    token, creator = login_as(monkeypatch, user_id)
    monkeypatch.setattr(main, "EVENT_INGEST_KEY", "test-ingest-secret")
    giveaway_id = "GW-VOTE-SNAPSHOT-" + uuid.uuid4().hex[:10].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    now = main.utc_now().isoformat()
    with main.db_conn() as db:
        db.execute(
            "INSERT INTO giveaway_participants(participant_id,giveaway_id,telegram_user_id,display_name,outcome,joined_at,name_moderation_status) "
            "VALUES(?,?,?,?,?,?,?)",
            ("snapshot-candidate", giveaway_id, str(user_id), "Snapshot Candidate", "pending", now, "approved"),
        )

    ingest_headers = {"X-ZEVIX-INGEST-KEY": "test-ingest-secret"}
    snapshot = client.post(
        f"/api/internal/giveaways/{giveaway_id}/participant-votes",
        headers=ingest_headers,
        json={"telegram_user_id": str(user_id), "votes_received": 12, "votes_version": 5, "event_id": "snapshot-v5"},
    )
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()["votes_received"] == 12

    stale = client.post(
        f"/api/internal/giveaways/{giveaway_id}/participant-votes",
        headers=ingest_headers,
        json={"telegram_user_id": str(user_id), "votes_received": 7, "votes_version": 4, "event_id": "snapshot-v4"},
    )
    assert stale.status_code == 200
    assert stale.json()["stale"] is True
    assert stale.json()["votes_received"] == 12

    history = client.get("/api/creator/participations", headers={"X-Telegram-InitData": token})
    assert history.status_code == 200
    item = next(row for row in history.json()["items"] if row["giveaway_id"] == giveaway_id)
    assert item["votes_received"] == 12
    assert item["standing"]["votes_received"] == 12


def test_disqualified_participants_are_removed_from_standings_and_return_after_restore(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    token, creator = login_as(monkeypatch, user_id)
    monkeypatch.setattr(main, "EVENT_INGEST_KEY", "test-ingest-secret")
    giveaway_id = "GW-DISQUALIFY-STANDING-" + uuid.uuid4().hex[:10].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    headers = {"X-ZEVIX-INGEST-KEY": "test-ingest-secret"}

    for telegram_id, name in [(user_id, "Own entry"), (user_id + 1, "Other entry")]:
        response = client.post(
            f"/api/internal/giveaways/{giveaway_id}/participants",
            headers=headers,
            json={
                "telegram_user_id": str(telegram_id),
                "display_name": name,
                "name_moderation_status": "approved",
                "is_disqualified": telegram_id == user_id,
            },
        )
        assert response.status_code == 200, response.text

    history = client.get("/api/creator/participations", headers={"X-Telegram-InitData": token})
    own = next(row for row in history.json()["items"] if row["giveaway_id"] == giveaway_id)
    assert own["is_disqualified"] is True
    assert own["standing"] is None

    # A previously queued event from an older Bot version has no
    # disqualification field and must not clear the newer owner decision.
    legacy_update = client.post(
        f"/api/internal/giveaways/{giveaway_id}/participants",
        headers=headers,
        json={
            "telegram_user_id": str(user_id),
            "display_name": "Own entry",
            "name_moderation_status": "approved",
        },
    )
    assert legacy_update.status_code == 200
    history = client.get("/api/creator/participations", headers={"X-Telegram-InitData": token})
    own = next(row for row in history.json()["items"] if row["giveaway_id"] == giveaway_id)
    assert own["is_disqualified"] is True
    assert own["standing"] is None

    restored = client.post(
        f"/api/internal/giveaways/{giveaway_id}/participants",
        headers=headers,
        json={
            "telegram_user_id": str(user_id),
            "display_name": "Own entry",
            "name_moderation_status": "approved",
            "is_disqualified": False,
        },
    )
    assert restored.status_code == 200
    history = client.get("/api/creator/participations", headers={"X-Telegram-InitData": token})
    own = next(row for row in history.json()["items"] if row["giveaway_id"] == giveaway_id)
    assert own["is_disqualified"] is False
    assert own["standing"] is not None


def test_leaderboard_shows_votes_ahead_of_second_and_third_for_first_place(monkeypatch):
    user_id = uuid.uuid4().int % 8_000_000_000 + 1_000_000_000
    token, creator = login_as(monkeypatch, user_id)
    giveaway_id = "GW-STANDING-LEAD-" + uuid.uuid4().hex[:10].upper()
    make_giveaway_for_participant(creator["creator_id"], giveaway_id)
    now = main.utc_now().isoformat()
    entries = [
        ("lead-first", str(user_id), 14),
        ("lead-second", str(user_id + 1), 10),
        ("lead-third", str(user_id + 2), 6),
    ]
    with main.db_conn() as db:
        for participant_id, telegram_id, score in entries:
            db.execute(
                "INSERT INTO giveaway_participants(participant_id,giveaway_id,telegram_user_id,display_name,outcome,joined_at,name_moderation_status) "
                "VALUES(?,?,?,?,?,?,?)",
                (participant_id, giveaway_id, telegram_id, participant_id, "pending", now, "approved"),
            )
            for index in range(score):
                db.execute(
                    "INSERT INTO giveaway_votes(vote_id,giveaway_id,candidate_telegram_user_id,voter_telegram_user_id,created_at,multi_vote_enabled) "
                    "VALUES(?,?,?,?,?,1)",
                    (f"{participant_id}-lead-vote-{index}", giveaway_id, telegram_id, str(user_id + 300 + index), now),
                )

    response = client.get("/api/creator/participations", headers={"X-Telegram-InitData": token})
    assert response.status_code == 200, response.text
    own = next(row for row in response.json()["items"] if row["giveaway_id"] == giveaway_id)
    standing = own["standing"]
    assert standing["rank"] == 1
    assert standing["score_gap_to_first"] == 0
    assert standing["score_gap_to_second"] == -4
    assert standing["score_gap_to_third"] == -8
