import hashlib
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import blackbox_files as files


def test_inventory_auth_ranges_revision_and_refresh(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    original = root / "P1-test" / "ingest" / "originals" / "clip.mp4"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"0123456789")
    generated = root / "P1-test" / "exports" / "other.mp4"
    generated.parent.mkdir()
    generated.write_bytes(b"generated")
    token = tmp_path / "hash"
    token.write_text(hashlib.sha256(b"test-token").hexdigest())
    monkeypatch.setenv("BLACKBOX_FILES_CREDENTIAL_FILE", str(token))
    monkeypatch.setattr(files, "inspect_video", lambda _: {"duration_seconds": 2.0, "codec": "h264", "width": 32, "height": 32})
    now = [0.0]
    store = files.FilesInventory(root, "desktop_test_identity", require_mount=False, clock=lambda: now[0])
    monkeypatch.setattr(files, "_inventory", store)
    store.scan()
    assert store.records == {}  # An unindexed new file must settle.
    now[0] = 31
    store.scan()
    app = FastAPI()
    app.include_router(files.router)
    with TestClient(app, base_url="https://test") as client:
        auth = {"Authorization": "Bearer test-token"}
        assert client.get("/api/blackbox-files/v1/assets").status_code == 401
        assert client.get("/api/blackbox-files/v1/assets", headers=auth).json()["total"] == 1
        row = client.get("/api/blackbox-files/v1/assets", headers=auth).json()["assets"][0]
        url = f"/api/blackbox-files/v1/assets/{row['asset_id']}/content?revision={row['revision']}"
        r = client.get(url, headers={**auth, "Range": "bytes=2-4"})
        assert r.status_code == 206, r.text
        assert (r.status_code, r.content, r.headers["content-range"]) == (206, b"234", "bytes 2-4/10")
        assert client.head(url, headers=auth).headers["content-length"] == "10"
        assert client.get(url, headers={**auth, "Range": "bytes=100-"}).status_code == 416
        assert client.get(url, headers={**auth, "Range": "bytes=2-4", "If-Range": '"old"'}).status_code == 200
        original.write_bytes(b"changed")
        assert client.get(url, headers=auth).status_code == 409
        token.write_text(hashlib.sha256(b"rotated").hexdigest())
        assert client.get(url, headers=auth).status_code == 401


def test_mount_failure_is_closed(tmp_path):
    store = files.FilesInventory(tmp_path, "desktop_test_identity")
    assert not store.mounted()


def test_files_listener_has_no_object_or_public_routes():
    from app.files_blackbox import app
    assert all(getattr(route, "path", "").startswith("/api/blackbox-files/v1/") for route in app.routes)


def test_canonical_listener_has_no_filesystem_routes():
    from app.private_blackbox import app
    assert not any(getattr(route, "path", "").startswith("/api/blackbox-files/") for route in app.routes)
