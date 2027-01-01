import hashlib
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
    usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(store.shutil, "disk_usage", lambda _: usage(100*1024**3, 0, 100*1024**3))
    app = FastAPI()
    app.include_router(store.router)
    return TestClient(app), root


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
