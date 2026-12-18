from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from cryptography.fernet import Fernet

from services.backup_service import BackupService, BackupConfigurationError
from services.health_monitor import HealthMonitorService, collect_metrics
from services.analytics import AnalyticsService
from services.bot_settings import BotSettingsService
from utils import premium_emoji
from storage.recovery import safe_boot


class FakeBot:
    def __init__(self):
        self.documents = []
        self.messages = []

    async def send_document(self, **kwargs):
        self.documents.append(kwargs)

    async def send_message(self, **kwargs):
        self.messages.append(kwargs)


class FakeRecord:
    def __init__(self, record_id, type_, data, status="active", created_at=time.time()):
        self.id = record_id
        self.type = type_
        self.data = data
        self.status = status
        self.created_at = created_at


class FakeRecords:
    def __init__(self, data):
        self.data = data
        self._next_id = 1

    async def list(self, type_, status=None):
        rows = list(self.data.get(type_, []))
        if status:
            rows = [r for r in rows if r.status == status]
        return rows

    async def find_one(self, type_, **fields):
        for row in self.data.get(type_, []):
            if all(row.data.get(key) == value for key, value in fields.items()):
                return row
        return None

    async def save(self, type_, data, status="active"):
        row = FakeRecord(f"fake-{self._next_id}", type_, dict(data), status)
        self._next_id += 1
        self.data.setdefault(type_, []).append(row)
        return row

    async def update(self, record_id, data=None, status=None):
        for rows in self.data.values():
            for row in rows:
                if row.id == record_id:
                    if data is not None:
                        row.data = dict(data)
                    if status is not None:
                        row.status = status
                    return row
        return None


class FakeStorage:
    def __init__(self, snapshot_path):
        self.snapshot_path = Path(snapshot_path)
        self.restored = []

    async def rebuild_indexes(self):
        if not self.snapshot_path.exists():
            return {"loaded": 0, "corrupt": 0}
        payload = json.loads(self.snapshot_path.read_text())
        self.restored = list(payload.get("records", {}).keys())
        return {"loaded": len(self.restored), "corrupt": 0}



def test_backup_is_encrypted_uploaded_and_retained(tmp_path):
    snapshot = tmp_path / "runtime" / "snapshot.json"
    snapshot.parent.mkdir()
    raw = json.dumps({"saved_at": 100, "records": {"gw_1": {"type": "GIVEAWAY"}}}).encode()
    snapshot.write_bytes(raw)
    key = Fernet.generate_key().decode()
    bot = FakeBot()
    service = BackupService(bot, -100123, key, str(tmp_path / "backups"), str(snapshot), retention_count=2)

    result = asyncio.run(service.create_backup())

    encrypted_file = Path(result["path"])
    assert encrypted_file.exists()
    assert encrypted_file.read_bytes() != raw
    assert Fernet(key.encode()).decrypt(encrypted_file.read_bytes()) == raw
    assert result["remote_uploaded"] is True
    assert len(bot.documents) == 1
    assert service.status()["backup_count"] == 1


def test_backup_disabled_without_key_and_restore_preserves_current_snapshot(tmp_path):
    snapshot = tmp_path / "runtime" / "snapshot.json"
    snapshot.parent.mkdir()
    snapshot.write_text('{"saved_at": 1, "records": {"old": {}}}')
    key = Fernet.generate_key().decode()
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    data = {"saved_at": 2, "records": {"active_giveaway": {"type": "GIVEAWAY", "status": "ACTIVE"}}}
    backup = backup_dir / "zevix_snapshot_20260101T000000Z.fernet"
    backup.write_bytes(Fernet(key.encode()).encrypt(json.dumps(data).encode()))

    disabled = BackupService(FakeBot(), -100, "", str(backup_dir), str(snapshot))
    assert not disabled.enabled
    try:
        asyncio.run(disabled.create_backup())
    except BackupConfigurationError:
        pass
    else:
        raise AssertionError("backup without encryption key should be disabled")

    enabled = BackupService(FakeBot(), -100, key, str(backup_dir), str(snapshot))
    restored = enabled.restore_latest_backup()
    assert restored["records"] == 1
    assert restored["preserved_snapshot"] is not None
    assert "active_giveaway" in json.loads(snapshot.read_text())["records"]
    assert Path(restored["preserved_snapshot"]).exists()


def test_safe_boot_restores_latest_encrypted_snapshot_if_local_snapshot_missing(tmp_path):
    snapshot = tmp_path / "runtime" / "snapshot.json"
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    key = Fernet.generate_key().decode()
    source = {"saved_at": 2, "records": {"gw_active": {"type": "GIVEAWAY", "status": "ACTIVE"}}}
    backup_file = backup_dir / "zevix_snapshot_20260101T000000Z.fernet"
    backup_file.write_bytes(Fernet(key.encode()).encrypt(json.dumps(source).encode()))
    storage = FakeStorage(snapshot)
    backup = BackupService(FakeBot(), -100, key, str(backup_dir), str(snapshot))

    result = asyncio.run(safe_boot(storage, backup_service=backup))

    assert result["backup_restored"] is True
    assert result["loaded"] == 1
    assert storage.restored == ["gw_active"]


def test_health_monitor_reports_metrics_and_deduplicates_alerts(tmp_path):
    bot = FakeBot()
    monitor = HealthMonitorService(
        bot, 42, memory_threshold=0, disk_threshold=0,
        cpu_pressure_percent_threshold=0, alert_cooldown_seconds=3600, path=str(tmp_path),
    )
    snapshot = monitor.snapshot()
    assert "disk_percent" in snapshot
    assert "memory_percent" in snapshot
    assert "load_per_core" in snapshot  # diagnostic only; never an alert source
    assert "disk" in snapshot["alerts"]
    assert ("memory" in snapshot["alerts"]) == (snapshot["memory_percent"] is not None)
    assert ("cpu_pressure" in snapshot["alerts"]) == (snapshot["cpu_pressure_percent"] is not None)

    asyncio.run(monitor.check_and_alert())
    asyncio.run(monitor.check_and_alert())
    expected_alerts = (
        1
        + int(snapshot["memory_percent"] is not None)
        + int(snapshot["cpu_pressure_percent"] is not None)
    )
    # Each available cgroup metric alerts once; unavailable cgroup metrics
    # remain unknown rather than falling back to host-wide values.
    assert len(bot.messages) == expected_alerts


def test_advanced_analytics_aggregates_recent_giveaways():
    now = time.time()
    records = FakeRecords({
        "GIVEAWAY": [
            FakeRecord("g1", "GIVEAWAY", {"title": "Current", "state": "ACTIVE", "host_id": 1}, created_at=now),
            FakeRecord("g2", "GIVEAWAY", {"title": "Old", "state": "ENDED", "host_id": 2}, created_at=now - 400 * 86400),
        ],
        "PARTICIPANT": [
            FakeRecord("p1", "PARTICIPANT", {"giveaway_id": "g1"}, "approved", created_at=now),
            FakeRecord("p2", "PARTICIPANT", {"giveaway_id": "g1"}, "pending_review", created_at=now),
        ],
        "VOTE": [
            FakeRecord("v1", "VOTE", {"giveaway_id": "g1"}, "valid", created_at=now),
            FakeRecord("v2", "VOTE", {"giveaway_id": "g1"}, "deducted", created_at=now),
        ],
        "MANUAL_VOTE": [],
    })
    analytics = AnalyticsService(records)
    result = asyncio.run(analytics.global_analytics(days=365))
    assert result["giveaways"] == 1
    assert result["active_giveaways"] == 1
    assert result["participants"] == 2
    assert result["approved_participants"] == 1
    assert result["pending_participants"] == 1
    assert result["valid_votes"] == 1
    assert result["deducted_votes"] == 1
    assert result["top_giveaways"][0]["title"] == "Current"


def test_bot_settings_persist_maintenance_and_premium_emoji_toggles():
    async def scenario():
        records = FakeRecords({"CONFIG": []})
        first = BotSettingsService(records)
        await first.load()
        assert first.maintenance_enabled is False

        await first.set_maintenance_enabled(True)
        await first.set_premium_emoji_enabled(False)
        assert first.maintenance_enabled is True
        assert premium_emoji.premium_emojis_enabled() is False

        restarted = BotSettingsService(records)
        await restarted.load()
        assert restarted.maintenance_enabled is True
        assert restarted.premium_emoji_enabled is False
        assert premium_emoji.premium_emojis_enabled() is False

    asyncio.run(scenario())


def test_new_numeric_config_values_fall_back_safely(monkeypatch):
    import importlib
    import sys

    monkeypatch.setenv("BOT_TOKEN", "123456:TEST_TOKEN_FOR_CONFIG_TEST")
    monkeypatch.setenv("OWNER_ID", "12345")
    monkeypatch.setenv("STORAGE_CHAT_ID", "-10012345")
    monkeypatch.setenv("BACKUP_INTERVAL_HOURS", "not-a-number")
    monkeypatch.setenv("BACKUP_RETENTION_COUNT", "invalid")
    monkeypatch.setenv("HEALTH_CHECK_INTERVAL_SECONDS", "bad")
    monkeypatch.setenv("HEALTH_MEMORY_PERCENT_THRESHOLD", "bad")

    sys.modules.pop("config", None)
    config = importlib.import_module("config")
    loaded = config.load_config()
    assert loaded.payments_enabled is False
    assert loaded.backup_interval_hours == 6.0
    assert loaded.backup_retention_count == 10
    assert loaded.health_check_interval_seconds == 300
    assert loaded.health_memory_percent_threshold == 90.0
    sys.modules.pop("config", None)
