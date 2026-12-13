"""Dependency-light Linux VPS health checks and deduplicated owner alerts."""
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


def collect_metrics(path: str = ".") -> dict[str, Any]:
    disk = shutil.disk_usage(path)
    load_1m = None
    try:
        load_1m = round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        pass
    cpu_count = os.cpu_count() or 1
    memory_pct = _memory_percent()
    return {
        "memory_percent": memory_pct,
        "disk_percent": round(disk.used / disk.total * 100, 1) if disk.total else 0.0,
        "disk_free_bytes": disk.free,
        "load_1m": load_1m,
        "load_per_core": round(load_1m / cpu_count, 2) if load_1m is not None else None,
        "cpu_count": cpu_count,
        "checked_at": time.time(),
    }


class HealthMonitorService:
    def __init__(
        self,
        bot: Any,
        owner_id: int,
        *,
        memory_threshold: float = 90.0,
        disk_threshold: float = 90.0,
        load_per_core_threshold: float = 1.5,
        alert_cooldown_seconds: int = 1800,
        path: str = ".",
    ):
        self.bot = bot
        self.owner_id = owner_id
        self.memory_threshold = memory_threshold
        self.disk_threshold = disk_threshold
        self.load_threshold = load_per_core_threshold
        self.cooldown = alert_cooldown_seconds
        self.path = path
        self._last_alert: dict[str, float] = {}

    def snapshot(self) -> dict[str, Any]:
        metrics = collect_metrics(self.path)
        alerts = []
        if metrics["memory_percent"] is not None and metrics["memory_percent"] >= self.memory_threshold:
            alerts.append("memory")
        if metrics["disk_percent"] >= self.disk_threshold:
            alerts.append("disk")
        if metrics["load_per_core"] is not None and metrics["load_per_core"] >= self.load_threshold:
            alerts.append("load")
        metrics["alerts"] = alerts
        return metrics

    async def check_and_alert(self) -> dict[str, Any]:
        metrics = self.snapshot()
        now = time.time()
        for key in metrics["alerts"]:
            last = self._last_alert.get(key, 0)
            if now - last < self.cooldown:
                continue
            self._last_alert[key] = now
            value = metrics.get({"memory": "memory_percent", "disk": "disk_percent", "load": "load_per_core"}[key])
            threshold = {"memory": self.memory_threshold, "disk": self.disk_threshold, "load": self.load_threshold}[key]
            measure = f"{value}%" if key in {"memory", "disk"} else str(value)
            limit = f"{threshold}%" if key in {"memory", "disk"} else str(threshold)
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=(
                        f"⚠️ ZEVIX VPS health warning: {key.upper()} metric is {measure}"
                        f" (configured threshold {limit}). Check /admin health and VPS metrics."
                    ),
                )
            except Exception:
                # Alerting must never disrupt the bot's core polling/jobs.
                pass
        return metrics
