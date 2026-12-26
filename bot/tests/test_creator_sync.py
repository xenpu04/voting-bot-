from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.creator_sync import CreatorSyncService


@pytest.mark.asyncio
async def test_repeated_premium_revocations_get_distinct_outbox_ids(tmp_path):
    """A second revoke after a re-grant must not be deduplicated as an old revoke."""
    # Enabled outbox configuration, but do not start the background worker.
    service = CreatorSyncService("https://creator.example", "test-ingest-key", str(tmp_path / "outbox.sqlite"))

    await service.enqueue_premium_access(12345, None, first_name="Alice")
    await service.enqueue_premium_access(12345, None, first_name="Alice")

    db = service._connect()
    try:
        rows = db.execute(
            "SELECT event_id,path,payload FROM creator_outbox ORDER BY id"
        ).fetchall()
    finally:
        db.close()

    assert len(rows) == 2
    assert rows[0]["event_id"] != rows[1]["event_id"]
    assert rows[0]["path"] == "/api/internal/users/12345/premium"
    assert rows[1]["path"] == "/api/internal/users/12345/premium"


@pytest.mark.asyncio
async def test_participant_vote_snapshot_uses_bot_total_and_monotonic_version(tmp_path):
    service = CreatorSyncService("", "", str(tmp_path / "outbox.sqlite"))
    captured = []

    async def capture(path, payload, event_id=None):
        captured.append((path, payload, event_id))

    service.enqueue = capture
    participant = SimpleNamespace(
        id="PARTICIPANT-123",
        version=17,
        data={"telegram_id": 12345, "votes": 9},
    )

    await service.enqueue_participant_snapshot("GW-123", participant)

    assert len(captured) == 1
    path, payload, event_id = captured[0]
    assert path == "/api/internal/giveaways/GW-123/participant-votes"
    assert payload["telegram_user_id"] == "12345"
    assert payload["votes_received"] == 9
    assert payload["votes_version"] == 17
    assert payload["event_id"] == event_id
    assert event_id == "participant-votes:GW-123:PARTICIPANT-123:17"


@pytest.mark.asyncio
async def test_participant_vote_snapshot_skips_invalid_telegram_identity(tmp_path):
    service = CreatorSyncService("", "", str(tmp_path / "outbox.sqlite"))
    called = False

    async def capture(path, payload, event_id=None):
        nonlocal called
        called = True

    service.enqueue = capture
    participant = SimpleNamespace(
        id="PARTICIPANT-INVALID",
        version=2,
        data={"telegram_id": "not-numeric", "votes": 3},
    )

    await service.enqueue_participant_snapshot("GW-123", participant)

    assert called is False


@pytest.mark.asyncio
async def test_participant_state_projection_carries_disqualification_flag(tmp_path):
    service = CreatorSyncService("", "", str(tmp_path / "outbox.sqlite"))
    captured = []

    async def capture(path, payload, event_id=None):
        captured.append((path, payload, event_id))

    service.enqueue = capture
    participant = SimpleNamespace(
        id="PARTICIPANT-STATE",
        status="approved",
        data={
            "telegram_id": 7654321,
            "username": "contestant",
            "name": "Contestant",
            "disqualified": True,
        },
    )
    user = SimpleNamespace(id=7654321, username="contestant")

    await service.enqueue_participant("GW-STATE", participant, user, "approved")

    assert captured[0][1]["is_disqualified"] is True


@pytest.mark.asyncio
async def test_giveaway_projection_carries_authoritative_self_vote_setting(tmp_path):
    service = CreatorSyncService("", "", str(tmp_path / "outbox.sqlite"))
    captured = []

    async def capture(path, payload, event_id=None):
        captured.append((path, payload, event_id))

    service.enqueue = capture
    giveaway = SimpleNamespace(
        id="GW-SELF-VOTE",
        created_at=1_700_000_000,
        data={
            "host_id": 12345,
            "channel_id": "-1001234567890",
            "title": "Self vote test",
            "allow_self_vote": True,
            "multi_vote_enabled": False,
        },
    )
    host = SimpleNamespace(id=12345, first_name="Owner", username="owner")

    await service.enqueue_giveaway(giveaway, host, "zevixvote_bot")

    assert len(captured) == 1
    path, payload, _ = captured[0]
    assert path == "/api/internal/giveaways/GW-SELF-VOTE"
    assert payload["allow_self_vote"] is True
    assert payload["multi_vote_enabled"] is False


@pytest.mark.parametrize("status_code", [400, 422])
@pytest.mark.asyncio
async def test_creator_outbox_permanently_discards_validation_errors_without_retry_loop(tmp_path, status_code):
    service = CreatorSyncService(
        "https://creator.example",
        "test-ingest-key",
        str(tmp_path / "outbox.sqlite"),
    )
    await service.enqueue("/api/internal/giveaways/GW-1/votes", {"event_id": "bad-event"}, event_id="bad-event")

    class RejectingClient:
        calls = 0

        async def post(self, *args, **kwargs):
            self.calls += 1
            return SimpleNamespace(status_code=status_code)

    client = RejectingClient()
    service._client = client

    assert await service.flush_once() == 0
    db = service._connect()
    try:
        row = db.execute(
            "SELECT sent_at,discarded_at,attempts,last_error FROM creator_outbox WHERE event_id=?",
            ("bad-event",),
        ).fetchone()
    finally:
        db.close()

    assert row["sent_at"] is None
    assert row["discarded_at"] is not None
    assert row["attempts"] == 1
    assert f"HTTP {status_code}" in row["last_error"]
    assert await service.flush_once() == 0
    assert client.calls == 1


@pytest.mark.asyncio
async def test_creator_outbox_keeps_http_404_retryable_for_out_of_order_projection(tmp_path):
    service = CreatorSyncService(
        "https://creator.example",
        "test-ingest-key",
        str(tmp_path / "outbox.sqlite"),
    )
    await service.enqueue("/api/internal/giveaways/GW-1/votes", {"event_id": "late-event"}, event_id="late-event")

    class MissingResourceClient:
        async def post(self, *args, **kwargs):
            return SimpleNamespace(status_code=404)

    service._client = MissingResourceClient()
    assert await service.flush_once() == 0

    db = service._connect()
    try:
        row = db.execute(
            "SELECT discarded_at,attempts,last_error FROM creator_outbox WHERE event_id=?",
            ("late-event",),
        ).fetchone()
    finally:
        db.close()

    assert row["discarded_at"] is None
    assert row["attempts"] == 1
    assert "HTTP 404" in row["last_error"]


@pytest.mark.asyncio
async def test_tracked_chat_projection_skips_private_dm_chats(tmp_path):
    service = CreatorSyncService("", "", str(tmp_path / "outbox.sqlite"))
    captured = []

    async def capture(path, payload, event_id=None):
        captured.append((path, payload, event_id))

    service.enqueue = capture
    private_chat = SimpleNamespace(
        id="PRIVATE-CHAT-1",
        version=2,
        data={"chat_id": "9146523985", "chat_type": "private", "title": "Private chat"},
    )

    await service.enqueue_tracked_chat(private_chat)

    assert captured == []


@pytest.mark.asyncio
async def test_tracked_chat_projection_keeps_group_channels(tmp_path):
    service = CreatorSyncService("", "", str(tmp_path / "outbox.sqlite"))
    captured = []

    async def capture(path, payload, event_id=None):
        captured.append((path, payload, event_id))

    service.enqueue = capture
    group_chat = SimpleNamespace(
        id="GROUP-CHAT-1",
        version=3,
        data={
            "chat_id": "-1001234567890",
            "chat_type": "supergroup",
            "title": "Zevix Group",
            "bot_status": "administrator",
            "bot_is_present": True,
            "bot_is_admin": True,
            "last_observed_at": "2026-12-15T13:00:00Z",
        },
    )

    await service.enqueue_tracked_chat(group_chat)

    assert len(captured) == 1
    assert captured[0][0] == "/api/internal/tracked-chats"
    assert captured[0][1]["chat_type"] == "supergroup"



@pytest.mark.asyncio
async def test_vote_details_projection_uses_monotonic_versions_for_switches(tmp_path):
    service = CreatorSyncService("", "", str(tmp_path / "outbox.sqlite"))
    captured = []

    async def capture(path, payload, event_id=None):
        captured.append((path, payload, event_id))

    service.enqueue = capture
    participant = SimpleNamespace(data={"telegram_id": 22222})
    user = SimpleNamespace(id=33333, full_name="Voter", username="voter")

    await service.enqueue_vote_details("GW-SWITCH", participant, user, "vote-stable", vote_version=1)
    await service.enqueue_vote_details("GW-SWITCH", participant, user, "vote-stable", vote_version=2)

    assert len(captured) == 2
    assert captured[0][0] == "/api/internal/giveaways/GW-SWITCH/votes"
    assert captured[0][1]["event_id"] == "vote-stable:v1"
    assert captured[0][1]["vote_version"] == 1
    assert captured[0][2] == "vote-stable:v1"
    assert captured[1][1]["event_id"] == "vote-stable:v2"
    assert captured[1][1]["vote_version"] == 2
    assert captured[1][2] == "vote-stable:v2"



@pytest.mark.asyncio
async def test_full_giveaway_snapshot_replays_campaign_participants_and_votes_in_order(tmp_path):
    service = CreatorSyncService("", "", str(tmp_path / "outbox.sqlite"))
    calls = []

    async def capture(path, payload, event_id=None):
        calls.append((path, payload, event_id))

    service.enqueue = capture
    approved = SimpleNamespace(
        id="P-APPROVED",
        version=8,
        status="approved",
        created_at=1.0,
        data={"telegram_id": 111, "name": "Approved Name", "votes": 5, "username": "approved"},
    )
    pending = SimpleNamespace(
        id="P-PENDING",
        version=3,
        status="pending_review",
        created_at=2.0,
        data={"telegram_id": 222, "name": "Private Name", "votes": 0, "username": "pending"},
    )
    valid_vote = SimpleNamespace(
        id="V-VALID",
        version=1,
        status="valid",
        created_at=3.0,
        data={"participant_id": "P-APPROVED", "voter_id": 333, "voter_name": "Voter", "voter_username": "voter"},
    )
    deducted_vote = SimpleNamespace(
        id="V-DEDUCTED",
        version=2,
        status="deducted",
        created_at=4.0,
        data={"participant_id": "P-APPROVED", "voter_id": 444, "voter_name": "Deducted"},
    )
    giveaway = SimpleNamespace(
        id="GW-1",
        version=2,
        created_at=0.0,
        status="ACTIVE",
        data={
            "host_id": 999,
            "channel_id": "-100123",
            "title": "Giveaway One",
            "state": "ACTIVE",
            "multi_vote_enabled": True,
        },
    )

    class FakeRecords:
        async def find_one(self, *_args, **_kwargs):
            return None

        async def find(self, type_, **kwargs):
            assert kwargs == {"giveaway_id": "GW-1"}
            return {"PARTICIPANT": [approved, pending], "VOTE": [valid_vote, deducted_vote]}[type_]

    class FakeBot:
        username = "zevixvote_bot"

        async def get_chat(self, _chat_id):
            return SimpleNamespace(username="grow_network", title="Grow Network")

    result = await service.enqueue_giveaway_snapshot(giveaway, FakeBot(), FakeRecords())

    paths = [item[0] for item in calls]
    assert paths[0] == "/api/internal/giveaways/GW-1"
    participant_path = "/api/internal/giveaways/GW-1/participants"
    snapshot_path = "/api/internal/giveaways/GW-1/participant-votes"
    vote_path = "/api/internal/giveaways/GW-1/votes"
    assert paths.count(participant_path) == 2
    assert paths.count(snapshot_path) == 2
    assert paths.count(vote_path) == 1
    assert paths.index(participant_path) < paths.index(snapshot_path) < paths.index(vote_path)

    pending_row = next(item for item in calls if item[0] == participant_path and item[1]["telegram_user_id"] == "222")
    assert pending_row[1]["display_name"] == "Hidden participant"
    assert pending_row[1]["name_moderation_status"] == "manual_review"

    approved_snapshot = next(item for item in calls if item[0] == snapshot_path and item[1]["telegram_user_id"] == "111")
    assert approved_snapshot[1]["votes_received"] == 5
    assert approved_snapshot[1]["votes_version"] == 8

    replayed_vote = next(item for item in calls if item[0] == vote_path)
    assert replayed_vote[2] == "creator-history:V-VALID"
    assert replayed_vote[1]["event_id"] == "creator-history:V-VALID"
    assert replayed_vote[1]["candidate_telegram_user_id"] == "111"
    assert replayed_vote[1]["voter_telegram_user_id"] == "333"
    assert not any(
        item[0] == vote_path and item[1]["voter_telegram_user_id"] == "444"
        for item in calls
    )  # membership-deducted vote must not be replayed as valid

    assert result == {"participants": 2, "vote_snapshots": 2, "vote_details": 1}


@pytest.mark.asyncio
async def test_participant_projection_uses_stable_event_id_for_replay(tmp_path):
    service = CreatorSyncService("", "", str(tmp_path / "outbox.sqlite"))
    captured = []

    async def capture(path, payload, event_id=None):
        captured.append(event_id)

    service.enqueue = capture
    participant = SimpleNamespace(
        id="P-1", version=4, status="approved",
        data={"telegram_id": 123, "name": "Name", "votes": 0},
    )
    user = SimpleNamespace(id=123, username=None)

    await service.enqueue_participant("GW-1", participant, user, "approved")
    await service.enqueue_participant("GW-1", participant, user, "approved")

    assert captured == [
        "participant:GW-1:P-1:4:approved",
        "participant:GW-1:P-1:4:approved",
    ]
