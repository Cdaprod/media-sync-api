import hashlib
import json
from collections import namedtuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import blackbox_objects as store
from app.storage.sources import Source


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def private_store(tmp_path, monkeypatch):
    root = tmp_path / "private"
    root.mkdir()
    (root / ".blackbox-storage-id").write_text("test-store-identity")
    monkeypatch.setenv("MEDIA_SYNC_PROJECTS_ROOT", str(tmp_path / "public"))
    monkeypatch.setenv("BLACKBOX_OBJECT_ROOT", str(root))
    monkeypatch.setenv("BLACKBOX_OBJECT_STORE_ID", "test-store-identity")
    monkeypatch.setenv("BLACKBOX_OBJECT_MAX_BYTES", str(1024**3))
    monkeypatch.setenv("BLACKBOX_OBJECT_READ_SHA256", sha(b"reader"))
    monkeypatch.setenv("BLACKBOX_OBJECT_WRITE_SHA256", sha(b"writer"))
    monkeypatch.setattr(store, "_is_mountpoint", lambda _: True)
    usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(store.shutil, "disk_usage", lambda _: usage(100*1024**3, 0, 100*1024**3))
    app = FastAPI()
    app.include_router(store.router)
    return TestClient(app, base_url="https://testserver"), root


READ = {"Authorization": "Bearer reader"}
WRITE = {"Authorization": "Bearer writer"}


def put(client, digest, data, offset, total, auth=WRITE):
    return client.put("/api/blackbox/v1/uploads/" + digest, content=data,
                      headers={**auth, "Upload-Offset": str(offset), "Upload-Length": str(total)})


def test_resume_verify_and_ranges(private_store):
    client, root = private_store
    data = b"0123456789abcdef"
    digest = sha(data)
    url = "/api/blackbox/v1/objects/" + digest
    assert put(client, digest, data[:5], 0, len(data)).json()["offset"] == 5
    status = client.get("/api/blackbox/v1/uploads/" + digest, headers=WRITE)
    assert status.json()["offset"] == 5 and not status.json()["complete"]
    assert put(client, digest, data[:5], 0, len(data)).status_code == 409
    assert client.get(url, headers=READ).status_code == 404
    assert put(client, digest, data[5:], 5, len(data)).json()["complete"]
    assert put(client, digest, data, 0, len(data)).json()["complete"]
    response = client.get(url, headers={**READ, "Range": "bytes=3-7"})
    assert response.status_code == 206 and response.content == data[3:8]
    assert response.headers["content-range"] == "bytes 3-7/16"
    assert response.headers["content-length"] == "5"
    assert response.headers["accept-ranges"] == "bytes"
    assert client.get(url, headers={**READ, "Range": "bytes=-3"}).content == data[-3:]
    assert client.get(url, headers={**READ, "Range": "bytes=99-"}).status_code == 416
    assert client.get(url, headers={**READ, "Range": "bytes=0-1", "If-Range": '"old"'}).status_code == 200
    assert client.get(url, headers={**READ, "If-None-Match": '"' + digest + '"'}).status_code == 304
    head = client.head(url, headers=READ)
    assert head.status_code == 200 and head.headers["content-length"] == str(len(data))
    assert (root / "objects" / (digest + ".mp4")).read_bytes() == data


def test_scopes_integrity_and_capacity(private_store, monkeypatch):
    client, root = private_store
    data = b"private bytes"
    digest = sha(data)
    url = "/api/blackbox/v1/objects/" + digest
    assert client.get(url).status_code == 401
    assert client.get(url, headers=WRITE).status_code == 401
    assert put(client, digest, data, 0, len(data), READ).status_code == 401
    assert client.get("/api/blackbox/v1/capacity", headers=READ).json()["store_id"] == "test-store-identity"
    assert put(client, digest, b"wrong", 0, 5).status_code == 422
    assert not (root / "objects" / (digest + ".mp4")).exists()
    assert put(client, digest, data, 0, len(data)).status_code == 200
    path = root / "objects" / (digest + ".mp4")
    path.write_bytes(b"corrupted")
    assert client.get(url, headers=READ).status_code == 503
    monkeypatch.setenv("BLACKBOX_OBJECT_MAX_BYTES", "2")
    assert put(client, sha(b"more"), b"more", 0, 4).status_code == 507


def test_disabled_volume_and_public_overlap_fail_closed(private_store, monkeypatch, tmp_path):
    client, root = private_store
    monkeypatch.setenv("BLACKBOX_OBJECT_STORE_ID", "wrong-store-identity")
    assert client.get("/api/blackbox/v1/capacity", headers=READ).status_code == 503
    monkeypatch.setenv("BLACKBOX_OBJECT_STORE_ID", "test-store-identity")
    monkeypatch.setenv("MEDIA_SYNC_PROJECTS_ROOT", str(root.parent))
    assert client.get("/api/blackbox/v1/capacity", headers=READ).status_code == 503
    with pytest.raises(ValueError):
        Source(name="unsafe", root=root)
    monkeypatch.delenv("BLACKBOX_OBJECT_ROOT")
    assert client.get("/api/blackbox/v1/capacity", headers=READ).status_code == 404


def test_symlink_objects_are_never_read(private_store, tmp_path):
    client, root = private_store
    data = b"payload"
    digest = sha(data)
    objects = root / "objects"
    objects.mkdir()
    elsewhere = tmp_path / "outside"
    elsewhere.write_bytes(data)
    (objects / (digest + ".mp4")).symlink_to(elsewhere)
    assert client.get("/api/blackbox/v1/objects/" + digest, headers=READ).status_code == 503


def test_mount_tls_and_rotation(private_store, monkeypatch, tmp_path):
    client, root = private_store
    url = "/api/blackbox/v1/capacity"
    assert client.get("http://testserver" + url, headers=READ).status_code == 403
    monkeypatch.setattr(store, "_is_mountpoint", lambda _: False)
    assert client.get(url, headers=READ).status_code == 503
    monkeypatch.setattr(store, "_is_mountpoint", lambda _: True)
    policy = tmp_path / "credentials.json"
    monkeypatch.setenv("BLACKBOX_OBJECT_CREDENTIAL_FILE", str(policy))
    policy.write_text(json.dumps({"read": [sha(b"reader"), sha(b"next")], "write": [sha(b"writer")]}))
    assert client.get(url, headers=READ).status_code == 200
    assert client.get(url, headers={"Authorization": "Bearer next"}).status_code == 200
    policy.write_text(json.dumps({"read": [sha(b"next")], "write": [sha(b"writer")]}))
    assert client.get(url, headers=READ).status_code == 401
    policy.write_text(json.dumps({"read": [sha(b"next")], "write": [sha(b"next")]}))
    assert client.get(url, headers={"Authorization": "Bearer next"}).status_code == 404


def test_interrupted_publication_recovers_and_quarantines(private_store):
    client, root = private_store
    data = b"recover after final write"
    digest = sha(data)
    assert put(client, digest, data[:4], 0, len(data)).status_code == 200
    # Simulate a crash after the final write but before publication.
    (root / ".partial" / (digest + ".part")).write_bytes(data)
    status = client.get("/api/blackbox/v1/uploads/" + digest, headers=WRITE)
    assert status.json()["complete"]
    assert client.get("/api/blackbox/v1/objects/" + digest, headers=READ).content == data
    bad = sha(b"expected")
    assert put(client, bad, b"incorrect", 0, 9).status_code == 422
    assert len(list((root / ".quarantine").glob("*.part"))) == 1
    assert put(client, bad, b"expected", 0, 8).json()["complete"]


def test_upload_length_lock_and_reserve(private_store, monkeypatch):
    client, root = private_store
    data = b"123456789"
    digest = sha(data)
    assert put(client, digest, data[:3], 0, len(data)).status_code == 200
    assert put(client, digest, data[3:4], 3, len(data) + 1).status_code == 409
    with store._writer_lock(root):
        assert put(client, digest, data[3:], 3, len(data)).status_code == 409
    monkeypatch.setenv("BLACKBOX_OBJECT_RESERVE_BYTES", str(101 * 1024**3))
    assert client.get("/api/blackbox/v1/capacity", headers=READ).json()["pressure"] == "full"
    assert put(client, digest, data[3:], 3, len(data)).status_code == 507


def test_reservations_prevent_overcommit(private_store, monkeypatch):
    client, _ = private_store
    monkeypatch.setenv("BLACKBOX_OBJECT_MAX_BYTES", "4096")
    assert put(client, sha(b"a" * 3900), b"a", 0, 3900).status_code == 200
    capacity = client.get("/api/blackbox/v1/capacity", headers=READ).json()
    assert capacity["reserved_bytes"] == 3899
    assert capacity["pressure"] == "high"
    assert put(client, sha(b"b" * 300), b"b", 0, 300).status_code == 507


def test_private_metrics_are_scoped_and_redacted(private_store):
    from app.private_blackbox import app
    client = TestClient(app, base_url="https://testserver")
    digest = sha(b"private fixture")
    assert client.get("/api/blackbox/v1/objects/" + digest, headers=READ).status_code == 404
    assert client.get("/api/blackbox/v1/metrics", headers=WRITE).status_code == 401
    response = client.get("/api/blackbox/v1/metrics", headers=READ)
    assert response.status_code == 200
    assert digest not in response.text and "Bearer" not in response.text
    assert any(row["http.route"] == "/api/blackbox/v1/objects/{sha256}"
               and row["http.response.status_code"] == 404 for row in response.json()["series"])
