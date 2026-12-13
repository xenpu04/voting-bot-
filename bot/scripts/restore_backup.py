#!/usr/bin/env python3
"""Restore an encrypted ZEVIX snapshot backup after a VPS/disk recovery.

Usage:
  BACKUP_ENCRYPTION_KEY='...' python scripts/restore_backup.py /path/to/backup.fernet

If a snapshot already exists, it is preserved as snapshot.pre_restore_*.json.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from dotenv import load_dotenv
from cryptography.fernet import Fernet


def restore(backup_path: Path, snapshot_path: Path, key: str) -> tuple[int, Path | None]:
    fernet = Fernet(key.encode("ascii"))
    raw = fernet.decrypt(backup_path.read_bytes())
    import json
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("records"), dict):
        raise ValueError("The backup file does not contain a valid ZEVIX snapshot")

    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    preserved = None
    if snapshot_path.exists():
        preserved = snapshot_path.with_name(f"snapshot.pre_restore_{int(__import__('time').time())}.json")
        preserved.write_bytes(snapshot_path.read_bytes())
        os.chmod(preserved, 0o600)

    tmp = snapshot_path.with_suffix(snapshot_path.suffix + ".restore.tmp")
    with open(tmp, "wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, snapshot_path)
    return len(payload["records"]), preserved


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Restore an encrypted ZEVIX bot application snapshot")
    parser.add_argument("backup_file", type=Path)
    parser.add_argument("--snapshot", type=Path, default=Path("runtime_cache/snapshot.json"))
    args = parser.parse_args()
    key = os.getenv("BACKUP_ENCRYPTION_KEY", "").strip()
    if not key:
        parser.error("BACKUP_ENCRYPTION_KEY is missing from .env or environment")
    try:
        count, preserved = restore(args.backup_file, args.snapshot, key)
    except Exception as exc:
        parser.error(f"Restore failed: {type(exc).__name__}: {exc}")
    print(f"Restored {count} records into {args.snapshot}")
    if preserved:
        print(f"Previous snapshot preserved at {preserved}")
    print("Restart the bot service to load the restored snapshot.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
