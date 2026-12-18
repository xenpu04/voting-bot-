from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from storage.release_state import (
    ReleaseStateError,
    verify_release_state,
    write_release_state,
)


def _campaign(giveaway_id="giveaway_live_1", *, channel_id=-100123, version=4):
    return SimpleNamespace(
        id=giveaway_id,
        version=version,
        data={"state": "ACTIVE", "channel_id": channel_id, "end_time": None},
    )


def _snapshot(path, campaigns):
    records = {
        item.id: {
            "type": "GIVEAWAY",
            "id": item.id,
            "version": item.version,
            "status": "ACTIVE",
            "data": item.data,
        }
        for item in campaigns
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"saved_at": 123.0, "records": records}), encoding="utf-8")


def test_release_state_round_trip_preserves_exact_active_campaign_set(tmp_path):
    snapshot = tmp_path / "runtime_cache" / "snapshot.json"
    state = tmp_path / "runtime_cache" / "release_state.json"
    campaigns = [_campaign("g1"), _campaign("g2", channel_id=-100456)]
    _snapshot(snapshot, campaigns)

    saved = write_release_state(campaigns, snapshot_path=snapshot, state_path=state)
    assert saved["active_giveaway_ids"] == ["g1", "g2"]
    assert state.exists()

    verified = verify_release_state(campaigns, snapshot_path=snapshot, state_path=state)
    assert verified["verified"] is True
    assert verified["active_giveaways"] == 2
    assert verified["active_giveaway_ids"] == ["g1", "g2"]
    assert not state.exists()


def test_release_state_blocks_when_snapshot_changes_after_shutdown(tmp_path):
    snapshot = tmp_path / "snapshot.json"
    state = tmp_path / "release_state.json"
    campaigns = [_campaign()]
    _snapshot(snapshot, campaigns)
    write_release_state(campaigns, snapshot_path=snapshot, state_path=state)

    snapshot.write_text(snapshot.read_text(encoding="utf-8") + " ", encoding="utf-8")

    with pytest.raises(ReleaseStateError, match="hash differs"):
        verify_release_state(campaigns, snapshot_path=snapshot, state_path=state)
    assert state.exists()


def test_release_state_blocks_when_an_active_campaign_is_missing(tmp_path):
    snapshot = tmp_path / "snapshot.json"
    state = tmp_path / "release_state.json"
    campaigns = [_campaign("g1"), _campaign("g2")]
    _snapshot(snapshot, campaigns)
    write_release_state(campaigns, snapshot_path=snapshot, state_path=state)

    with pytest.raises(ReleaseStateError, match="IDs differ"):
        verify_release_state([campaigns[0]], snapshot_path=snapshot, state_path=state)
    assert state.exists()


def test_release_state_blocks_when_snapshot_campaign_status_is_not_active(tmp_path):
    snapshot = tmp_path / "snapshot.json"
    state = tmp_path / "release_state.json"
    campaigns = [_campaign()]
    _snapshot(snapshot, campaigns)
    write_release_state(campaigns, snapshot_path=snapshot, state_path=state)
    payload = json.loads(snapshot.read_text(encoding="utf-8"))
    payload["records"]["giveaway_live_1"]["data"]["state"] = "ENDED"
    snapshot.write_text(json.dumps(payload), encoding="utf-8")
    # Keep the manifest hash matching to isolate the campaign-state check.
    manifest = json.loads(state.read_text(encoding="utf-8"))
    import hashlib
    manifest["snapshot_sha256"] = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    state.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ReleaseStateError, match="not ACTIVE"):
        verify_release_state(campaigns, snapshot_path=snapshot, state_path=state)


def test_release_state_is_optional_for_first_boot_or_unclean_shutdown(tmp_path):
    snapshot = tmp_path / "snapshot.json"
    state = tmp_path / "release_state.json"
    assert verify_release_state([], snapshot_path=snapshot, state_path=state) is None


def test_release_state_refuses_to_write_if_snapshot_is_missing(tmp_path):
    with pytest.raises(ReleaseStateError, match="snapshot is missing"):
        write_release_state([], snapshot_path=tmp_path / "missing.json", state_path=tmp_path / "release.json")
