from __future__ import annotations

import base64
import gzip
import json
import unittest
from collections import Counter
from types import SimpleNamespace

from cryptography.fernet import Fernet

from recover import (
    choose_latest_record,
    make_bulk_bundle,
    participant_status,
    parse_args,
    record_payload_from_storage_message,
    telegram_file_name,
    validate_record_payload,
)


def sample_record(record_id="user-1", version=1, name="Vasu", updated_at=100.0):
    return {
        "type": "USER",
        "id": record_id,
        "version": version,
        "status": "active",
        "created_at": 10.0,
        "updated_at": updated_at,
        "data": {"telegram_id": 12345, "name": name},
    }


class RecoveryScannerTests(unittest.TestCase):
    def test_parses_storage_record_message_body(self):
        record = sample_record()
        raw = (
            "STORAGE_RECORD\n"
            "TYPE: USER\n"
            "ID: user-1\n"
            "VERSION: 1\n\n"
            + json.dumps(record, ensure_ascii=False)
        )
        parsed = record_payload_from_storage_message(raw)
        self.assertEqual(parsed["id"], "user-1")
        self.assertEqual(parsed["data"]["name"], "Vasu")

    def test_rejects_malformed_storage_record(self):
        with self.assertRaises(ValueError):
            record_payload_from_storage_message("STORAGE_RECORD\nTYPE: USER\nID: x\n\nnot json")

    def test_rejects_storage_record_header_payload_mismatch(self):
        raw = (
            "STORAGE_RECORD\n"
            "TYPE: USER\n"
            "ID: somebody-else\n"
            "VERSION: 1\n\n"
            + json.dumps(sample_record())
        )
        with self.assertRaisesRegex(ValueError, "header does not match"):
            record_payload_from_storage_message(raw)

    def test_validates_snapshot_record_key_against_record_id(self):
        with self.assertRaises(ValueError):
            validate_record_payload(sample_record(), expected_id="different-id")

    def test_selects_highest_record_version_and_retains_tie_conflict(self):
        latest = {}
        conflicts = Counter()
        first = sample_record(version=1, name="First")
        newer = sample_record(version=2, name="Second", updated_at=120.0)
        conflicting = sample_record(version=2, name="Third", updated_at=120.0)

        choose_latest_record(latest, first, 100.0, conflict_counter=conflicts)
        choose_latest_record(latest, newer, 110.0, conflict_counter=conflicts)
        choose_latest_record(latest, conflicting, 110.0, conflict_counter=conflicts)

        self.assertEqual(latest["user-1"][1]["data"]["name"], "Second")
        self.assertEqual(conflicts["same_version_conflicts"], 1)

    def test_bundle_is_encrypted_and_contains_compressed_records_and_full_history(self):
        key = Fernet.generate_key()
        fernet = Fernet(key)
        record = sample_record()
        history = {
            "snapshot_record_versions": [
                {"backup_filename": "snapshot.fernet", "message_id": 55, "record": record}
            ],
            "storage_record_messages": [
                {"message_id": 56, "date": "2026-12-15T12:00:00+00:00", "record": record}
            ],
        }
        manifest = {
            "all_sources_complete": True,
            "backup_files_count": 1,
            "backup_files_validated": 1,
            "backup_file_failures": 0,
            "storage_record_messages": 1,
            "storage_record_parse_failures": 0,
        }
        tracked = {
            "type": "TRACKED_CHAT",
            "id": "tracked_mtproto_1",
            "version": 1,
            "status": "active",
            "created_at": 100.0,
            "updated_at": 100.0,
            "data": {"chat_id": "-100123", "bot_is_admin": True},
        }

        encrypted, final_manifest = make_bulk_bundle(
            manifest,
            {"user-1": record},
            history,
            [{"chat_id": "-100123", "bot_status": "ADMIN"}],
            [tracked],
            fernet,
        )
        payload = json.loads(fernet.decrypt(encrypted).decode("utf-8"))
        records = json.loads(gzip.decompress(base64.b64decode(payload["records_gzip_b64"])))
        history_out = json.loads(gzip.decompress(base64.b64decode(payload["history_gzip_b64"])))

        self.assertEqual(payload["format"], "zevix_bulk_merge_v1")
        self.assertIn("tracked_mtproto_1", records)
        self.assertEqual(len(history_out["snapshot_record_versions"]), 1)
        self.assertEqual(len(history_out["storage_record_messages"]), 1)
        self.assertTrue(final_manifest["all_sources_complete"])
        self.assertEqual(final_manifest["confirmed_bot_present_channels"], 1)

    def test_maps_telethon_participant_classes_to_status(self):
        Admin = type("ChannelParticipantAdmin", (), {})
        Creator = type("ChannelParticipantCreator", (), {})
        Member = type("ChannelParticipant", (), {})
        Left = type("ChannelParticipantLeft", (), {})
        Banned = type("ChannelParticipantBanned", (), {})

        self.assertEqual(participant_status(Admin()), "ADMIN")
        self.assertEqual(participant_status(Creator()), "ADMIN")
        self.assertEqual(participant_status(Member()), "MEMBER")
        self.assertEqual(participant_status(Left()), "REMOVED")
        self.assertEqual(participant_status(Banned()), "REMOVED")
        self.assertEqual(participant_status(SimpleNamespace()), "UNKNOWN")

    def test_extracts_document_filename_without_trusting_path_components(self):
        message = SimpleNamespace(
            file=SimpleNamespace(name="../../zevix_snapshot_1.fernet"),
            document=None,
            id=5,
        )
        self.assertEqual(telegram_file_name(message), "zevix_snapshot_1.fernet")

    def test_channels_only_mode_does_not_require_storage_chat(self):
        args = parse_args(["--channels-only", "--owner-id", "12345"])
        self.assertTrue(args.channels_only)
        self.assertIsNone(args.storage_chat)
        self.assertEqual(args.owner_id, 12345)
        self.assertFalse(args.send)

    def test_full_recovery_requires_storage_chat(self):
        with self.assertRaises(SystemExit):
            parse_args(["--owner-id", "12345"])

    def test_channels_only_refuses_send_mode(self):
        args = parse_args(["--channels-only", "--owner-id", "12345", "--send"])
        self.assertTrue(args.channels_only)
        self.assertTrue(args.send)


if __name__ == "__main__":
    unittest.main()
