"""Encrypted backup and restore for the local persistent snapshot.

The encryption key is supplied only by BACKUP_ENCRYPTION_KEY. It must never
be stored in the repository, logs, Telegram messages or backup files.
"""
from __future__ import annotations
import json
import logging
import os
import time
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger("backup_service")


class BackupService:
    def __init__(self, bot, storage_chat_id: int, encryption_key: str,
                 backup_dir: str = "runtime_cache/backups", retention_count: int = 10):
        self.bot = bot
        self.storage_chat_id = storage_chat_id
        self.backup_dir = Path(backup_dir)
        self.retention_count = max(2, int(retention_count))
        self._key = encryption_key.strip()
        self.enabled = False
        self.reason = "BACKUP_ENCRYPTION_KEY is not configured"
        self._fernet = None
        if self._key:
            try:
                self._fernet = Fernet(self._key.encode("ascii"))
                self.enabled = True
                self.reason = ""
            except Exception:
                self.reason = "BACKUP_ENCRYPTION_KEY is invalid"
        self.backup_dir.mkdir(parents=True, exist_ok=True)

    def status(self) -> dict:
        files = sorted(self.backup_dir.glob("zevix_snapshot_*.fernet"), key=lambda p: p.stat().st_mtime)
        return {
            "enabled": self.enabled, "reason": self.reason,
            "backup_count": len(files), "latest_backup": files[-1].name if files else None,
            "backup_dir": str(self.backup_dir),
        }

    async def create_backup(self, upload_to_telegram: bool = True) -> dict:
        if not self.enabled or self._fernet is None:
            raise RuntimeError("Encrypted backup is not enabled")
        snapshot = Path(os.getenv("DATABASE_DIR", "runtime_cache")) / "snapshot.json"
        if not snapshot.exists():
            raise FileNotFoundError("Persistent snapshot does not exist")
        payload = snapshot.read_bytes()
        encrypted = self._fernet.encrypt(payload)
        filename = f"zevix_snapshot_{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}.fernet"
        target = self.backup_dir / filename
        temp = target.with_suffix(".tmp")
        temp.write_bytes(encrypted)
        os.chmod(temp, 0o600)
        os.replace(temp, target)
        remote_uploaded = False
        if upload_to_telegram:
            try:
                with target.open("rb") as file:
                    await self.bot.send_document(
                        chat_id=self.storage_chat_id,
                        document=file,
                        caption=f"Encrypted ZEVIX snapshot · {filename}",
                    )
                remote_uploaded = True
            except Exception:
                logger.exception("Encrypted backup upload to private storage chat failed")
        self._prune()
        return {"filename": filename, "remote_uploaded": remote_uploaded, "bytes": len(encrypted)}

    def restore_latest_backup(self) -> dict | None:
        if not self.enabled or self._fernet is None:
            raise RuntimeError("Encrypted backup is not enabled")
        files = sorted(self.backup_dir.glob("zevix_snapshot_*.fernet"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files:
            try:
                raw = self._fernet.decrypt(path.read_bytes())
                parsed = json.loads(raw)
                if not isinstance(parsed, dict) or not isinstance(parsed.get("records"), dict):
                    raise ValueError("Snapshot structure is invalid")
                target = Path(os.getenv("DATABASE_DIR", "runtime_cache")) / "snapshot.json"
                temp = target.with_suffix(".restore.tmp")
                temp.write_bytes(raw)
                os.chmod(temp, 0o600)
                os.replace(temp, target)
                return {"filename": path.name, "records": len(parsed["records"])}
            except (InvalidToken, ValueError, json.JSONDecodeError, OSError):
                logger.exception("Could not restore encrypted backup %s", path.name)
                continue
        return None

    def _prune(self) -> None:
        files = sorted(self.backup_dir.glob("zevix_snapshot_*.fernet"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files[self.retention_count:]:
            try:
                path.unlink()
            except OSError:
                logger.warning("Could not prune old backup %s", path.name)
