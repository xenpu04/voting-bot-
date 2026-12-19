from __future__ import annotations

from types import SimpleNamespace

import pytest

from services import health_monitor


def test_collect_metrics_uses_cgroup_memory_and_cpu_pressure(monkeypatch):
    def fake_read_text(path, encoding=None):
        value = str(path)
        values = {
            "/sys/fs/cgroup/memory.current": "50000000",
            "/sys/fs/cgroup/memory.max": "100000000",
            "/sys/fs/cgroup/cpu.pressure": (
                "some avg10=12.34 avg60=10.00 avg300=5.00 total=12345\\n"
                "full avg10=0.20 avg60=0.10 avg300=0.05 total=123"
            ),
            "/sys/fs/cgroup/cpu.max": "150000 100000",
        }
        if value in values:
            return values[value]
        raise FileNotFoundError(value)

    monkeypatch.setattr(health_monitor.Path, "read_text", fake_read_text)
    monkeypatch.setattr(health_monitor.os, "sched_getaffinity", lambda _pid: {0, 1, 2, 3})
    monkeypatch.setattr(health_monitor.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(health_monitor.os, "getloadavg", lambda: (6.0, 3.0, 2.0))
    monkeypatch.setattr(
        health_monitor.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(total=1000, used=300, free=700),
    )

    metrics = health_monitor.collect_metrics("/")

    assert metrics["effective_cpu_capacity"] == 1.5
    assert metrics["cpu_count"] == 8
    assert metrics["load_1m_per_core"] == 4.0
    assert metrics["load_5m_per_core"] == 2.0
    assert metrics["load_per_core"] == 2.0
    assert metrics["memory_percent"] == 50.0
    assert metrics["cpu_pressure_percent"] == 12.34


def test_memory_metric_never_falls_back_to_host_meminfo(monkeypatch):
    def fake_read_text(path, encoding=None):
        if str(path) == "/proc/meminfo":
            return "MemTotal: 1000 kB\\nMemAvailable: 500 kB\\n"
        raise FileNotFoundError(str(path))

    monkeypatch.setattr(health_monitor.Path, "read_text", fake_read_text)
    assert health_monitor._memory_percent() is None


def test_cpu_pressure_missing_is_unknown_not_host_load(monkeypatch):
    def fake_read_text(path, encoding=None):
        raise FileNotFoundError(str(path))

    monkeypatch.setattr(health_monitor.Path, "read_text", fake_read_text)
    assert health_monitor._cpu_pressure_percent() is None


@pytest.mark.asyncio
async def test_cpu_pressure_alert_requires_two_consecutive_high_samples():
    class FakeBot:
        def __init__(self):
            self.sent = []

        async def send_message(self, **kwargs):
            self.sent.append(kwargs)

    bot = FakeBot()
    monitor = health_monitor.HealthMonitorService(
        bot, owner_id=123, cpu_pressure_percent_threshold=15.0, alert_cooldown_seconds=300
    )
    metrics = {
        "memory_percent": 30.0,
        "cpu_pressure_percent": 19.0,
        "disk_percent": 30.0,
        "disk_free_bytes": 100,
        # A huge host load is diagnostic only and must not generate an alert.
        "load_per_core": 19.0,
        "load_1m_per_core": 24.0,
        "effective_cpu_capacity": 1.5,
        "cpu_count": 8,
        "alerts": ["cpu_pressure"],
    }
    monitor.snapshot = lambda: dict(metrics)
    await monitor.check_and_alert()
    assert bot.sent == []
    await monitor.check_and_alert()
    assert len(bot.sent) == 1
    assert "CPU PRESSURE" in bot.sent[0]["text"]
    assert "19.0%" in bot.sent[0]["text"]


@pytest.mark.asyncio
async def test_high_host_load_without_container_pressure_does_not_alert():
    class FakeBot:
        def __init__(self):
            self.sent = []

        async def send_message(self, **kwargs):
            self.sent.append(kwargs)

    bot = FakeBot()
    monitor = health_monitor.HealthMonitorService(bot, owner_id=123)
    metrics = {
        "memory_percent": 30.0,
        "cpu_pressure_percent": None,
        "disk_percent": 30.0,
        "disk_free_bytes": 100,
        "load_per_core": 100.0,
        "alerts": [],
    }
    monitor.snapshot = lambda: dict(metrics)
    await monitor.check_and_alert()
    await monitor.check_and_alert()
    assert bot.sent == []
