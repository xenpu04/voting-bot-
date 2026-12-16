"""Dependency-light Linux/container health checks and deduplicated owner alerts."""
from __future__ import annotations
import os
import shutil
import time
from pathlib import Path
from typing import Any


def _memory_percent() -> float | None:
    try:
        values: dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            key, value = line.split(":", 1)
            if key in {"MemTotal", "MemAvailable"}:
                values[key] = int(value.strip().split()[0])
        total, available = values["MemTotal"], values["MemAvailable"]
        return round((1 - available / total) * 100, 1) if total else None
    except (OSError, ValueError, KeyError):
        return None


def effective_cpu_capacity() -> float:
    """Return CPU capacity visible to this process, respecting affinity/cgroups."""
    capacities: list[float] = []
    try:
        affinity = os.sched_getaffinity(0)
        if affinity:
            capacities.append(float(len(affinity)))
    except (AttributeError, OSError, TypeError):
        pass
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text(encoding="ascii").split()[:2]
        if quota != "max":
            quota_value, period_value = int(quota), int(period)
            if quota_value > 0 and period_value > 0:
                capacities.append(quota_value / period_value)
    except (OSError, ValueError, IndexError):
        pass
    try:
        quota_value = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text(encoding="ascii").strip())
        period_value = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text(encoding="ascii").strip())
        if quota_value > 0 and period_value > 0:
            capacities.append(quota_value / period_value)
    except (OSError, ValueError):
        pass
    return max(0.01, round(min(capacities), 2)) if capacities else float(os.cpu_count() or 1)


def collect_metrics(path: str = ".") -> dict[str, Any]:
    disk = shutil.disk_usage(path)
    load_1m = load_5m = None
    try:
        averages = os.getloadavg()
        load_1m = round(averages[0], 2)
        load_5m = round(averages[1], 2) if len(averages) > 1 else load_1m
    except (AttributeError, OSError):
        pass
    cpu_count = os.cpu_count() or 1
    cpu_capacity = effective_cpu_capacity()
    memory_pct = _memory_percent()
    load_1m_per_core = round(load_1m / cpu_capacity, 2) if load_1m is not None else None
    load_5m_per_core = round(load_5m / cpu_capacity, 2) if load_5m is not None else None
    return {
        "memory_percent": memory_pct,
        "disk_percent": round(disk.used / disk.total * 100, 1) if disk.total else 0.0,
        "disk_free_bytes": disk.free,
        "load_1m": load_1m, "load_5m": load_5m,
        "load_1m_per_core": load_1m_per_core, "load_5m_per_core": load_5m_per_core,
        "load_per_core": load_5m_per_core,
        "cpu_count": cpu_count, "effective_cpu_capacity": cpu_capacity,
        "checked_at": time.time(),
    }


class HealthMonitorService:
    def __init__(
        self, bot: Any, owner_id: int, *, memory_threshold: float = 90.0,
        disk_threshold: float = 90.0, load_per_core_threshold: float = 1.5,
        alert_cooldown_seconds: int = 1800, path: str = ".",
    ):
        self.bot = bot
        self.owner_id = owner_id
        self.memory_threshold = memory_threshold
        self.disk_threshold = disk_threshold
        self.load_threshold = load_per_core_threshold
        self.cooldown = alert_cooldown_seconds
        self.path = path
        self._last_alert: dict[str, float] = {}
        self._high_samples: dict[str, int] = {}

    def snapshot(self) -> dict[str, Any]:
        metrics = collect_metrics(self.path)
        alerts = []
        if metrics["memory_percent"] is not None and metrics["memory_percent"] >= self.memory_threshold:
            alerts.append("memory")
        if metrics["disk_percent"] >= self.disk_threshold:
            alerts.append("disk")
        # Five-minute average prevents one transient load spike from paging Owner.
        if metrics["load_per_core"] is not None and metrics["load_per_core"] >= self.load_threshold:
            alerts.append("load")
        metrics["alerts"] = alerts
        return metrics

    async def check_and_alert(self) -> dict[str, Any]:
        metrics = self.snapshot()
        now = time.time()
        active_alerts = set(metrics["alerts"])
        for key in ("memory", "disk", "load"):
            if key not in active_alerts:
                self._high_samples[key] = 0
        for key in metrics["alerts"]:
            if key == "load":
                self._high_samples[key] = self._high_samples.get(key, 0) + 1
                if self._high_samples[key] < 2:
                    continue
            if now - self._last_alert.get(key, 0) < self.cooldown:
                continue
            self._last_alert[key] = now
            value = metrics.get({"memory": "memory_percent", "disk": "disk_percent", "load": "load_per_core"}[key])
            threshold = {"memory": self.memory_threshold, "disk": self.disk_threshold, "load": self.load_threshold}[key]
            measure = f"{value}%" if key in {"memory", "disk"} else str(value)
            limit = f"{threshold}%" if key in {"memory", "disk"} else str(threshold)
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=f"⚠️ ZEVIX VPS health warning: {key.upper()} metric is {measure} (configured threshold {limit}). Check /admin health and VPS metrics.",
                )
            except Exception:
                pass
        return metrics
