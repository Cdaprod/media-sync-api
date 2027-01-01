import json

import pytest

from scripts.intelligence_snapshot import copy_snapshot, inspect
from scripts.qualify_intelligence_snapshot import make_fixture, qualify


def test_coordinated_snapshot_copy_and_restore(tmp_path):
    result = qualify(tmp_path)
    assert result["verified"] and result["sqlite_query_verified"]
    assert result["files"] == 4 and result["sqlite_integrity_checked"] == 1


def test_copy_refuses_overwrite_and_unqualified_restore(tmp_path):
    source = tmp_path / "source"
    make_fixture(source)
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(FileExistsError):
        copy_snapshot(source, existing)
    with pytest.raises(ValueError):
        copy_snapshot(source, source / "nested")
    with pytest.raises(OSError):
        copy_snapshot(source, tmp_path / "restore", restore=True)
    with pytest.raises(ValueError, match="capacity"):
        copy_snapshot(source, tmp_path / "low-space", reserve_bytes=2**63)


def test_changed_payload_is_rejected(tmp_path):
    source = tmp_path / "source"
    make_fixture(source)
    (source / "vectors.snapshot").write_bytes(b"changed")
    with pytest.raises(ValueError, match="integrity"):
        inspect(source)


def test_uncoordinated_and_traversing_manifests_are_rejected(tmp_path):
    source = tmp_path / "source"
    make_fixture(source)
    path = source / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["consistency_method"] = "independent"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="Coordinated"):
        inspect(source)
    manifest["consistency_method"] = "coordinated-frozen-export"
    manifest["files"][0]["path"] = "../outside"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="entry"):
        inspect(source)
