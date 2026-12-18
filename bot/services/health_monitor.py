"""Dependency-light Linux/container health checks and deduplicated owner alerts."""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Any


def _memory_percent() -> float | None:
    """Return this container's cgroup memory use, never host-wide /proc/meminfo."""
    candidates = (
        ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory.max"),
        (
            "/sys/fs/cgroup/memory/memory.usage_in_bytes",
            "/sys/fs/cgroup/memory/memory.limit_in_bytes",
        ),
    )
    for usage_path, limit_path in candidates:
        try:
            usage_raw = Path(usage_path).read_text(encoding="ascii").strip()
            limit_raw = Path(limit_path).read_text(encoding="ascii").strip()
            if limit_raw.lower() == "max":
                continue
            usage, limit = int(usage_raw), int(limit_raw)
            # cgroup v1 uses a very large sentinel when no memory limit exists.
            if usage < 0 or limit <= 0 or limit >= (1 << 60):
                continue
            return round(min(100.0, max(0.0, usage / limit * 100)), 1)
        except (OSError, ValueError):
            continue
    return None


def _cpu_pressure_percent() -> float | None:
    """Read cgroup CPU PSI (avg10); /proc/loadavg is host-wide in containers."""
    try:
        content = Path("/sys/fs/cgroup/cpu.pressure").read_text(encoding="ascii")
    except OSError:
        return None

    for line in content.splitlines():
        parts = line.split()
        if not parts or parts[0] != "some":
            continue
        for item in parts[1:]:
            if item.startswith("avg10="):
                try:
                    return round(min(100.0, max(0.0, float(item.split("=", 1)[1]))), 2)
                except ValueError:
                    return None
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
    # Keep host load averages for diagnostic display only. They are NOT used
    # for container alerts because /proc/loadavg is shared with the host.
    load_1m = load_5m = None
    try:
        averages = os.getloadavg()
        load_1m = round(averages[0], 2)
        load_5m = round(averages[1], 2) if len(averages) > 1 else load_1m
    except (AttributeError, OSError):
        pass
    cpu_count = os.cpu_count() or 1
    cpu_capacity = effective_cpu_capacity()
    load_1m_per_core = round(load_1m / cpu_capacity, 2) if load_1m is not None else None
    load_5m_per_core = round(load_5m / cpu_capacity, 2) if load_5m is not None else None
    return {
        "memory_percent": _memory_percent(),
        "cpu_pressure_percent": _cpu_pressure_percent(),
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
        disk_threshold: float = 90.0, cpu_pressure_percent_threshold: float = 20.0,
        load_per_core_threshold: float | None = None,
        alert_cooldown_seconds: int = 1800, path: str = ".",
    ):
        self.bot = bot
        self.owner_id = owner_id
        self.memory_threshold = memory_threshold
        self.disk_threshold = disk_threshold
        self.cpu_pressure_threshold = cpu_pressure_percent_threshold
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
        pressure = metrics["cpu_pressure_percent"]
        if pressure is not None and pressure >= self.cpu_pressure_threshold:
            alerts.append("cpu_pressure")
        metrics["alerts"] = alerts
        return metrics

    async def check_and_alert(self) -> dict[str, Any]:
        metrics = self.snapshot()
        now = time.time()
        active_alerts = set(metrics["alerts"])
        for key in ("memory", "disk", "cpu_pressure"):
            if key not in active_alerts:
                self._high_samples[key] = 0
        value_keys = {
            "memory": "memory_percent",
            "disk": "disk_percent",
            "cpu_pressure": "cpu_pressure_percent",
        }
        thresholds = {
            "memory": self.memory_threshold,
            "disk": self.disk_threshold,
            "cpu_pressure": self.cpu_pressure_threshold,
        }
        for key in metrics["alerts"]:
            if key == "cpu_pressure":
                self._high_samples[key] = self._high_samples.get(key, 0) + 1
                if self._high_samples[key] < 2:
                    continue
            if now - self._last_alert.get(key, 0) < self.cooldown:
                continue
            self._last_alert[key] = now
            value = metrics.get(value_keys[key])
            threshold = thresholds[key]
            measure = f"{value}%" if key in {"memory", "disk", "cpu_pressure"} else str(value)
            limit = f"{threshold}%" if key in {"memory", "disk", "cpu_pressure"} else str(threshold)
            label = "CPU PRESSURE" if key == "cpu_pressure" else key.upper()
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=f"⚠️ ZEVIX VPS health warning: {label} metric is {measure} (configured threshold {limit}). Check /admin health and container metrics.",
                )
            except Exception:
                pass
        return metrics
