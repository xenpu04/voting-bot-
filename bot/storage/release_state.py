"""Fail-closed checkpoint for graceful Bot releases.

Telegram Bot API polling is single-consumer per bot token. The local snapshot
is the authoritative restart source; this manifest makes a clean redeploy
prove that the exact pre-shutdown snapshot and active giveaway set survived.
It never reconstructs campaigns and never rewrites giveaway data.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Iterable, Any

DEFAULT_SNAPSHOT_PATH = Path("runtime_cache/snapshot.json")
DEFAULT_RELEASE_STATE_PATH = Path("runtime_cache/release_state.json")
SCHEMA_VERSION = 1


class ReleaseStateError(RuntimeError):
    """Raised when a clean-restart checkpoint cannot be verified."""


def _campaign_summary(record: Any) -> dict[str, Any]:
    data = getattr(record, "data", {}) or {}
    return {
        "giveaway_id": str(getattr(record, "id", "")),
        "version": int(getattr(record, "version", 0) or 0),
        "channel_id": str(data.get("channel_id", "")),
        "end_time": data.get("end_time"),
    }


def write_release_state(
    active_giveaways: Iterable[Any],
    *,
    snapshot_path: str | Path = DEFAULT_SNAPSHOT_PATH,
    state_path: str | Path = DEFAULT_RELEASE_STATE_PATH,
) -> dict[str, Any]:
    """Atomically record the exact snapshot hash and active giveaway IDs."""
    snapshot = Path(snapshot_path)
    target = Path(state_path)
    if not snapshot.is_file():
        raise ReleaseStateError("Persistent snapshot is missing; release checkpoint was not written.")

    raw = snapshot.read_bytes()
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseStateError("Persistent snapshot is not valid UTF-8 JSON.") from exc
    if not isinstance(decoded, dict) or not isinstance(decoded.get("records"), dict):
        raise ReleaseStateError("Persistent snapshot has an invalid records map.")

    campaigns = sorted(
        (_campaign_summary(item) for item in active_giveaways),
        key=lambda item: item["giveaway_id"],
    )
    if any(not item["giveaway_id"] for item in campaigns):
        raise ReleaseStateError("An active giveaway has no stable record ID.")

    record_map = decoded["records"]
    for campaign in campaigns:
        item = record_map.get(campaign["giveaway_id"])
        if not isinstance(item, dict) or item.get("type") != "GIVEAWAY":
            raise ReleaseStateError(
                f"Active giveaway {campaign['giveaway_id']} is absent from the persistent snapshot."
            )
        data = item.get("data") or {}
        if str(data.get("state", "")).upper() != "ACTIVE":
            raise ReleaseStateError(
                f"Active giveaway {campaign['giveaway_id']} is not ACTIVE in the snapshot."
            )

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "created_at": time.time(),
        "snapshot_sha256": hashlib.sha256(raw).hexdigest(),
        "active_giveaway_ids": [item["giveaway_id"] for item in campaigns],
        "campaigns": campaigns,
    }

    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target.parent, 0o700)
    except OSError:
        pass
    tmp = target.with_name(target.name + ".tmp")
    encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode("utf-8")
    with open(tmp, "wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    try:
        dir_fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass
    return manifest


def verify_release_state(
    active_giveaways: Iterable[Any],
    *,
    snapshot_path: str | Path = DEFAULT_SNAPSHOT_PATH,
    state_path: str | Path = DEFAULT_RELEASE_STATE_PATH,
    consume: bool = True,
) -> dict[str, Any] | None:
    """Verify a prior graceful-shutdown checkpoint before polling resumes.

    Returns None when no clean-shutdown checkpoint exists (e.g. first boot
    or an abrupt host kill). A present but invalid checkpoint is a hard
    failure: do not poll against an empty, stale, or replaced data volume.
    """
    snapshot = Path(snapshot_path)
    target = Path(state_path)
    if not target.exists():
        return None
    try:
        manifest = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseStateError("Release checkpoint is unreadable; startup is blocked.") from exc
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        raise ReleaseStateError("Release checkpoint schema is unsupported; startup is blocked.")
    if not snapshot.is_file():
        raise ReleaseStateError("Checkpoint exists but persistent snapshot is missing; startup is blocked.")

    raw = snapshot.read_bytes()
    actual_hash = hashlib.sha256(raw).hexdigest()
    if actual_hash != manifest.get("snapshot_sha256"):
        raise ReleaseStateError(
            "Persistent snapshot hash differs from the last clean shutdown. "
            "The Bot will not start polling until the original volume or a verified backup is restored."
        )
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseStateError("Persistent snapshot is unreadable; startup is blocked.") from exc
    record_map = decoded.get("records") if isinstance(decoded, dict) else None
    if not isinstance(record_map, dict):
        raise ReleaseStateError("Persistent snapshot records map is invalid; startup is blocked.")

    expected_ids = manifest.get("active_giveaway_ids")
    if not isinstance(expected_ids, list) or any(not isinstance(item, str) or not item for item in expected_ids):
        raise ReleaseStateError("Release checkpoint active giveaway list is invalid.")
    actual_ids = sorted(str(getattr(item, "id", "")) for item in active_giveaways)
    if actual_ids != sorted(expected_ids):
        raise ReleaseStateError(
            "Active giveaway IDs differ from the last clean shutdown. "
            "Polling remains blocked to prevent silent campaign loss."
        )

    for giveaway_id in expected_ids:
        record = record_map.get(giveaway_id)
        if not isinstance(record, dict) or record.get("type") != "GIVEAWAY":
            raise ReleaseStateError(f"Giveaway {giveaway_id} is missing from the persistent snapshot.")
        data = record.get("data") or {}
        if str(data.get("state", "")).upper() != "ACTIVE":
            raise ReleaseStateError(f"Giveaway {giveaway_id} is not ACTIVE in the persistent snapshot.")

    result = {
        "verified": True,
        "snapshot_sha256": actual_hash,
        "active_giveaways": len(expected_ids),
        "active_giveaway_ids": sorted(expected_ids),
        "checkpoint_created_at": manifest.get("created_at"),
    }
    if consume:
        target.unlink()
    return result
