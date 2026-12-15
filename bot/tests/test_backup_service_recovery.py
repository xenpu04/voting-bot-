from __future__ import annotations

import json

import pytest
from cryptography.fernet import Fernet, InvalidToken

from services.backup_service import BackupService


def test_decrypt_backup_payload_is_read_only_and_returns_original_json(tmp_path):
    key = Fernet.generate_key().decode("ascii")
    fernet = Fernet(key)
    raw = b'{\n  "format": "zevix",\n  "records": {"r1": {"type": "USER"}}\n}\n'
    backup_path = tmp_path / "old.fernet"
    backup_path.write_bytes(fernet.encrypt(raw))
    current_snapshot = tmp_path / "snapshot.json"
    current_snapshot.write_text('{"records": {"live": {}}}', encoding="utf-8")

    service = BackupService(
        bot=None,
        storage_chat_id=-100123,
        encryption_key=key,
        backup_dir=str(tmp_path / "backups"),
        snapshot_path=str(current_snapshot),
    )

    payload = service.decrypt_backup_payload(str(backup_path))

    assert payload["format"] == "zevix"
    assert payload["records"]["r1"]["type"] == "USER"
    assert current_snapshot.read_text(encoding="utf-8") == '{"records": {"live": {}}}'


def test_decrypt_backup_bytes_and_restore_keep_exact_original_bytes(tmp_path):
    key = Fernet.generate_key().decode("ascii")
    fernet = Fernet(key)
    raw = b'{\n  "records": {"legacy": {"version": 2}},\n  "extra": true\n}\n'
    backup_path = tmp_path / "old.fernet"
    backup_path.write_bytes(fernet.encrypt(raw))
    snapshot_path = tmp_path / "runtime" / "snapshot.json"
    snapshot_path.parent.mkdir()
    snapshot_path.write_bytes(b'{"records":{"live":{"status":"ACTIVE"}}}')

    service = BackupService(
        bot=None,
        storage_chat_id=-100123,
        encryption_key=key,
        backup_dir=str(tmp_path / "backups"),
        snapshot_path=str(snapshot_path),
    )

    assert service.decrypt_backup_bytes(str(backup_path)) == raw
    result = service.restore_backup(str(backup_path), overwrite=True)

    assert snapshot_path.read_bytes() == raw
    assert result["records"] == 1
    preserved = result["preserved_snapshot"]
    assert preserved is not None
    assert (tmp_path / "runtime" / Path(preserved).name).read_bytes() == b'{"records":{"live":{"status":"ACTIVE"}}}'


def test_decrypt_rejects_wrong_key_without_changing_snapshot(tmp_path):
    right_key = Fernet.generate_key().decode("ascii")
    wrong_key = Fernet.generate_key().decode("ascii")
    encrypted = Fernet(right_key.encode("ascii")).encrypt(b'{"records": {}}')
    backup_path = tmp_path / "old.fernet"
    backup_path.write_bytes(encrypted)
    snapshot_path = tmp_path / "snapshot.json"
    snapshot_path.write_text('{"records": {"current": {}}}', encoding="utf-8")

    service = BackupService(
        bot=None,
        storage_chat_id=-100123,
        encryption_key=wrong_key,
        backup_dir=str(tmp_path / "backups"),
        snapshot_path=str(snapshot_path),
    )

    with pytest.raises(ValueError, match="could not be decrypted"):
        service.decrypt_backup_payload(str(backup_path))
    assert snapshot_path.read_text(encoding="utf-8") == '{"records": {"current": {}}}'
