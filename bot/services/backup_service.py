"""Encrypted snapshot backup and restore support for VPS deployments.

Only the application snapshot is backed up. Environment files, bot tokens,
API keys, source code and virtual environments are never included.
"""
from __future__ import annotations

import io
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger("backup")


class BackupConfigurationError(ValueError):
    pass


class BackupService:
    def __init__(
        self,
        bot: Any,
        storage_chat_id: int,
        encryption_key: str,
        backup_dir: str = "runtime_cache/backups",
        snapshot_path: str = "runtime_cache/snapshot.json",
        retention_count: int = 10,
    ):
        self.bot = bot
        self.storage_chat_id = storage_chat_id
        self.backup_dir = Path(backup_dir)
        self.snapshot_path = Path(snapshot_path)
        self.retention_count = max(2, int(retention_count))
        self._fernet: Fernet | None = None
        self.disabled_reason: str | None = None
        if not encryption_key:
            self.disabled_reason = "BACKUP_ENCRYPTION_KEY is not configured"
        else:
            try:
                self._fernet = Fernet(encryption_key.encode("ascii"))
            except (ValueError, UnicodeEncodeError):
                self.disabled_reason = "BACKUP_ENCRYPTION_KEY is not a valid Fernet key"

    @property
    def enabled(self) -> bool:
        return self._fernet is not None

    def status(self) -> dict[str, Any]:
        files = sorted(self.backup_dir.glob("zevix_snapshot_*.fernet")) if self.backup_dir.exists() else []
        return {
            "enabled": self.enabled,
            "reason": self.disabled_reason,
            "backup_count": len(files),
            "latest_backup": files[-1].name if files else None,
            "backup_dir": str(self.backup_dir),
            "snapshot_exists": self.snapshot_path.exists(),
        }

    async def create_backup(self, *, upload_to_telegram: bool = True) -> dict[str, Any]:
        if self._fernet is None:
            raise BackupConfigurationError(self.disabled_reason or "Encrypted backup is disabled")
        if not self.snapshot_path.exists():
            raise FileNotFoundError(f"Snapshot not found: {self.snapshot_path}")

        raw = self.snapshot_path.read_bytes()
        # Validate before copying so we do not promote an unreadable snapshot.
        decoded = json.loads(raw.decode("utf-8"))
        if not isinstance(decoded, dict) or not isinstance(decoded.get("records"), dict):
            raise ValueError("Snapshot format is invalid; backup was not created")

        encrypted = self._fernet.encrypt(raw)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.backup_dir, 0o700)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        filename = f"zevix_snapshot_{stamp}.fernet"
        target = self.backup_dir / filename
        tmp = target.with_suffix(target.suffix + ".tmp")
        with open(tmp, "wb") as handle:
            handle.write(encrypted)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)

        remote_uploaded = False
        remote_error = None
        if upload_to_telegram and self.storage_chat_id:
            try:
                payload = io.BytesIO(encrypted)
                payload.name = filename
                await self.bot.send_document(
                    chat_id=self.storage_chat_id,
                    document=payload,
                    caption=(
                        "🔐 <b>ZEVIX encrypted application snapshot backup</b>\n"
                        f"Created: {stamp}\n"
                        "This file contains application records only; it does not contain .env secrets."
                    ),
                    parse_mode="HTML",
                )
                remote_uploaded = True
            except Exception as exc:  # local encrypted copy remains valid
                remote_error = type(exc).__name__
                logger.warning("Encrypted snapshot backup could not be uploaded to Telegram storage chat: %s", exc)

        self._prune_old_backups()
        return {
            "filename": filename,
            "bytes": len(encrypted),
            "remote_uploaded": remote_uploaded,
            "remote_error": remote_error,
            "path": str(target),
        }

    def _prune_old_backups(self) -> None:
        files = sorted(self.backup_dir.glob("zevix_snapshot_*.fernet"), key=lambda p: p.stat().st_mtime)
        for old in files[:-self.retention_count]:
            try:
                old.unlink()
            except OSError as exc:
                logger.warning("Could not prune old backup %s: %s", old.name, exc)

    def decrypt_backup_bytes(self, backup_path: str) -> bytes:
        """Decrypt a Fernet file and return its original bytes without side effects."""
        if self._fernet is None:
            raise BackupConfigurationError(self.disabled_reason or "Encrypted backup is disabled")
        encrypted = Path(backup_path).read_bytes()
        try:
            return self._fernet.decrypt(encrypted)
        except InvalidToken as exc:
            raise ValueError("Backup could not be decrypted; check the backup key") from exc

    def decrypt_backup_payload(self, backup_path: str) -> dict[str, Any]:
        """Decrypt and validate a snapshot without mutating the live snapshot."""
        raw = self.decrypt_backup_bytes(backup_path)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Decrypted backup is not valid UTF-8 JSON") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("records"), dict):
            raise ValueError("Decrypted backup has an invalid snapshot structure")
        return payload

    def restore_backup(self, backup_path: str, *, overwrite: bool = False) -> dict[str, Any]:
        """Decrypt and validate a backup, preserving the current snapshot first."""
        raw = self.decrypt_backup_bytes(backup_path)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Decrypted backup is not valid UTF-8 JSON") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("records"), dict):
            raise ValueError("Decrypted backup has an invalid snapshot structure")

        self.snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        preserved_path = None
        if self.snapshot_path.exists():
            if not overwrite:
                raise FileExistsError("Current snapshot exists; use overwrite=True after taking a separate backup")
            stamp = int(time.time())
            preserved = self.snapshot_path.with_name(f"snapshot.pre_restore_{stamp}.json")
            preserved.write_bytes(self.snapshot_path.read_bytes())
            os.chmod(preserved, 0o600)
            preserved_path = str(preserved)

        tmp = self.snapshot_path.with_suffix(self.snapshot_path.suffix + ".restore.tmp")
        with open(tmp, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.snapshot_path)
        return {"records": len(payload["records"]), "preserved_snapshot": preserved_path}

    def latest_backup_path(self) -> Path | None:
        files = sorted(self.backup_dir.glob("zevix_snapshot_*.fernet"), key=lambda p: p.stat().st_mtime) if self.backup_dir.exists() else []
        return files[-1] if files else None

    def restore_latest_backup(self) -> dict[str, Any] | None:
        latest = self.latest_backup_path()
        if latest is None:
            return None
        return self.restore_backup(str(latest), overwrite=self.snapshot_path.exists())
