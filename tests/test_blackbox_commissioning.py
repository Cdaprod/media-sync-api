import hashlib
import json
import logging

import pytest

from app.api.blackbox_objects import PrivateAccessFilter
from app.private_blackbox import app as private_app
from scripts import blackbox_store_audit as audit
from scripts.blackbox_migration_plan import plan


def evidence():
    digest = hashlib.sha256(b"fixture").hexdigest()
    return {"kind": "canonical_full", "local_copy_id": "copy-1", "local_full_bytes": 7,
            "source_revision": "revision-1", "profile": "standard", "encoder_version": "v1",
            "sha256": digest, "local_verified": True, "reference_committed": True,
            "retention_satisfied": True, "backup_satisfied": True, "other_valid_derivatives": 1,
            "prefix_id": "prefix-1", "prefix_bytes": 3,
            "desktop": {"sha256": digest, "size": 7, "store_id": "test-store-identity",
                        "mount_verified": True, "publication_verified": True,
                        "range_qualified": True, "recovery_tested": True}}


def test_planner_requires_all_gates_and_counts_unique_copies():
    a = evidence()
    result = plan([a, a, {"kind": "startup_prefix"}])
    assert result["potential_full_copy_bytes"] == 7
    assert result["retained_prefix_bytes"] == 3
    b = evidence()
    b["backup_satisfied"] = False
    assert plan([a, b])["potential_full_copy_bytes"] == 0
    b = evidence()
    b["other_valid_derivatives"] = 0
    assert plan([b])["potential_full_copy_bytes"] == 0
    b = evidence()
    b["desktop"]["sha256"] = "0" * 64
    assert plan([b])["records_by_stage"] == {"LOCAL_VERIFIED": 1}
    b["local_full_bytes"] = 8
    with pytest.raises(ValueError):
        plan([a, b])


def test_audit_is_read_only_and_detects_corruption(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "_is_mountpoint", lambda _: True)
    (tmp_path / ".blackbox-storage-id").write_text("test-store-identity")
    (tmp_path / "objects").mkdir()
    digest = hashlib.sha256(b"original").hexdigest()
    path = tmp_path / "objects" / (digest + ".mp4")
    path.write_bytes(b"corrupt")
    before = path.read_bytes()
    result = audit.audit(tmp_path, "test-store-identity", True)
    assert result["corrupt"] == 1 and result["verified"] == 0
    assert path.read_bytes() == before
    with pytest.raises(ValueError):
        audit.audit(tmp_path, "wrong", True)


def test_private_routes_are_absent_from_public_app(env_settings):
    from app.main import app as public_app
    prefixes = ("/api/blackbox/", "/api/blackbox-files/")
    assert not any(getattr(r, "path", "").startswith(prefixes) for r in public_app.routes)
    assert all(getattr(r, "path", "").startswith(prefixes) for r in private_app.routes)


def test_access_log_redaction():
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "%s",
                               ("client", "GET", "/api/blackbox/v1/objects/secret?x=1", "1.1", 200), None)
    assert PrivateAccessFilter().filter(record)
    assert record.args[2] == "/api/blackbox/[redacted]"
