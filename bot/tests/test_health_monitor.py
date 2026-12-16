from __future__ import annotations

from types import SimpleNamespace

import pytest

from services import health_monitor


def test_collect_metrics_uses_container_cpu_quota_and_five_minute_load(monkeypatch):
    def fake_read_text(path, encoding=None):
        value = str(path)
        if value == "/proc/meminfo":
            return "MemTotal: 1000 kB\nMemAvailable: 500 kB\n"
        if value == "/sys/fs/cgroup/cpu.max":
            return "150000 100000"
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


@pytest.mark.asyncio
async def test_load_alert_requires_two_consecutive_high_samples():
    class FakeBot:
        def __init__(self):
            self.sent = []
        async def send_message(self, **kwargs):
            self.sent.append(kwargs)

    bot = FakeBot()
    monitor = health_monitor.HealthMonitorService(
        bot, owner_id=123, load_per_core_threshold=1.5, alert_cooldown_seconds=300
    )
    metrics = {
        "memory_percent": 30.0,
        "disk_percent": 30.0,
        "disk_free_bytes": 100,
        "load_per_core": 1.9,
        "load_1m_per_core": 2.4,
        "effective_cpu_capacity": 1.5,
        "cpu_count": 8,
        "alerts": ["load"],
    }
    monitor.snapshot = lambda: dict(metrics)
    await monitor.check_and_alert()
    assert bot.sent == []
    await monitor.check_and_alert()
    assert len(bot.sent) == 1
