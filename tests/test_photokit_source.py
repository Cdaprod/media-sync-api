import hashlib
import importlib
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.sources.photokit import PhotoKitAdapter


@pytest.fixture
def photo_app(tmp_path, monkeypatch):
    token = tmp_path / "upstream-token"
    token.write_text("scoped-upstream-test")
    access = tmp_path / "access-hash"
    access.write_text(hashlib.sha256(b"explorer-test").hexdigest())
    monkeypatch.setenv("MEDIA_SYNC_PROJECTS_ROOT", str(tmp_path / "projects"))
    monkeypatch.setenv("MEDIA_SYNC_TEMP_ROOT", str(tmp_path / "temp"))
    monkeypatch.setenv("MEDIA_SYNC_AUTO_REINDEX", "0")
    monkeypatch.setenv("MEDIA_SYNC_PHOTOKIT_ORIGIN", "https://blackbox.test")
    monkeypatch.setenv("MEDIA_SYNC_PHOTOKIT_STORE_ID", "test_store_identity")
    monkeypatch.setenv("MEDIA_SYNC_PHOTOKIT_TOKEN_FILE", str(token))
    monkeypatch.setenv("MEDIA_SYNC_PHOTOKIT_ACCESS_HASH_FILE", str(access))
    monkeypatch.delenv("MEDIA_SYNC_PHOTOKIT_CA_FILE", raising=False)
    config.reset_settings_cache()
    items = []
    bodies = {}
    calls = []
    state = {"offline": False}

    def add_item(n):
        asset = f"{n:032x}"
        body = (f"synthetic video {n} ".encode() * 1000)
        bodies[asset] = body
        items.insert(0, {"asset_id": asset, "revision": "rev-" + str(n),
                         "source": "apple_photos", "title": f"Clip {n}", "duration_seconds": 2.0,
                         "representation": {"kind": "canonical", "profile": "standard",
                                            "encoder": "native-640x480-v1",
                                            "digest": hashlib.sha256(body).hexdigest(),
                                            "size": len(body), "store_id": "test_store_identity"},
                         "artwork_available": False})

    for i in range(18):
        add_item(i + 1)

    def upstream(request):
        calls.append((request.method, request.url.path))
        assert request.headers["authorization"] == "Bearer scoped-upstream-test"
        if state["offline"]:
            raise httpx.ConnectError("offline", request=request)
        path = request.url.path
        if path == "/api/media/durable/publications":
            start = int(request.url.params.get("cursor", 0))
            limit = int(request.url.params["limit"])
            query = request.url.params.get("query", "").lower()
            found = [x for x in items if query in x["title"].lower()]
            page = found[start:start + limit]
            nxt = str(start + limit) if start + limit < len(found) else None
            return httpx.Response(200, json={"items": page, "next_cursor": nxt})
        match = re.fullmatch(r"/api/media/durable/publications/([0-9a-f]{32})", path)
        if match:
            found = next((x for x in items if x["asset_id"] == match[1]
                          and x["revision"] == request.url.params.get("revision")), None)
            return httpx.Response(200, json=found) if found else httpx.Response(404)
        match = re.fullmatch(r"/api/media/durable/([0-9a-f]{32})/video", path)
        if match:
            body = bodies[match[1]]
            digest = hashlib.sha256(body).hexdigest()
            headers = {"ETag": '"' + digest + '"', "Content-Length": str(len(body))}
            status = 200
            if "range" in request.headers:
                start, end = map(int, request.headers["range"][6:].split("-"))
                headers["Content-Range"] = f"bytes {start}-{end}/{len(body)}"
                body = body[start:end + 1]
                headers["Content-Length"] = str(len(body))
                status = 206
            return httpx.Response(status, headers=headers, stream=httpx.ByteStream(b"" if request.method == "HEAD" else body))
        raise AssertionError("Unexpected upstream route")

    def client(self):
        return httpx.Client(base_url="https://blackbox.test", transport=httpx.MockTransport(upstream),
                            headers={"Authorization": "Bearer scoped-upstream-test"})

    monkeypatch.setattr(PhotoKitAdapter, "client", client)
    import app.main
    importlib.reload(app.main)
    with TestClient(app.main.create_app(), base_url="https://explorer.test") as browser:
        yield browser, items, bodies, calls, state, access, add_item, tmp_path
    config.reset_settings_cache()


AUTH = {"Authorization": "Bearer explorer-test"}


def test_paginated_discovery_and_new_publications(photo_app):
    client, items, _, calls, _, _, add, _ = photo_app
    assert all(s["name"] != "apple_photos" for s in client.get("/api/sources").json())
    assert client.get("/api/source-media/apple_photos").status_code == 401
    first = client.get("/api/source-media/apple_photos?limit=7", headers=AUTH).json()
    second = client.get("/api/source-media/apple_photos?limit=7&cursor=" + first["next_cursor"], headers=AUTH).json()
    third = client.get("/api/source-media/apple_photos?limit=7&cursor=" + second["next_cursor"], headers=AUTH).json()
    assert len(first["media"] + second["media"] + third["media"]) == 18
    assert third["next_cursor"] is None
    assert all(x["read_only"] and x["representation"]["kind"] == "canonical" for x in first["media"])
    assert any(p["source"] == "apple_photos" for p in client.get("/api/projects", headers=AUTH).json())
    add(19)
    latest = client.get("/api/projects/Apple-Photos/media?source=apple_photos&limit=1", headers=AUTH).json()
    assert latest["media"][0]["title"] == "Clip 19"
    filtered = client.get("/api/source-media/apple_photos?query=Clip%2019", headers=AUTH).json()
    assert len(filtered["media"]) == 1
    assert all(method == "GET" for method, _ in calls)


def test_stream_head_ranges_and_revision_authorization(photo_app):
    client, items, bodies, calls, *_ = photo_app
    row = client.get("/api/source-media/apple_photos?limit=1", headers=AUTH).json()["media"][0]
    url, body = row["stream_url"], bodies[row["asset_id"]]
    assert client.get(url).status_code == 401
    head = client.head(url, headers=AUTH)
    assert head.status_code == 200 and int(head.headers["content-length"]) == len(body)
    etag = head.headers["etag"]
    part = client.get(url, headers={**AUTH, "Range": "bytes=10-49", "If-Range": etag})
    assert part.status_code == 206 and part.content == body[10:50]
    assert part.headers["content-range"] == f"bytes 10-49/{len(body)}"
    assert client.get(url, headers={**AUTH, "Range": "bytes=9999999-"}).status_code == 416
    assert client.get(url, headers={**AUTH, "Range": "bytes=0-3", "If-Range": '"old"'}).content == body
    items[0]["revision"] = "changed"
    assert client.get(url, headers=AUTH).status_code == 404
    assert all(method in ("GET", "HEAD") for method, _ in calls)


def test_all_eighteen_synthetic_publications_stream_without_acquisition(photo_app):
    client, _, bodies, calls, *_ = photo_app
    rows = client.get("/api/projects/Apple-Photos/media?source=apple_photos", headers=AUTH).json()["media"]
    assert len(rows) == 18
    for row in rows:
        response = client.get(row["stream_url"], headers={**AUTH, "Range": "bytes=0-31"})
        assert response.status_code == 206
        assert response.content == bodies[row["asset_id"]][:32]
        assert response.headers["etag"] == '"' + row["representation"]["digest"] + '"'
    assert all(method == "GET" for method, _ in calls)


def test_offline_does_not_block_local_and_session_revocation(photo_app):
    client, _, _, _, state, access, _, root = photo_app
    assert client.post("/api/projects", json={"name": "Local"}).status_code == 201
    assert client.post("/api/source-session").status_code == 401
    login = client.post("/api/source-session", headers=AUTH)
    assert login.status_code == 200
    assert "HttpOnly" in login.headers["set-cookie"] and "Secure" in login.headers["set-cookie"]
    assert client.get("/api/source-media/apple_photos?limit=1").status_code == 200
    state["offline"] = True
    projects = client.get("/api/projects").json()
    assert any(p["source"] == "primary" for p in projects)
    assert any(p["source"] == "apple_photos" and not p["source_accessible"] for p in projects)
    assert client.get("/api/source-media/apple_photos").status_code == 503
    assert client.get("/api/library").status_code == 200
    access.write_text(hashlib.sha256(b"rotated").hexdigest())
    assert client.get("/api/source-media/apple_photos").status_code == 401


def test_store_identity_and_redirect_fail_closed(photo_app, monkeypatch):
    client, items, *_ = photo_app
    items[0]["representation"]["store_id"] = "other_store_identity"
    assert client.get("/api/source-media/apple_photos?limit=1", headers=AUTH).status_code == 503
    monkeypatch.setattr(PhotoKitAdapter, "client", lambda self: httpx.Client(
        base_url="https://blackbox.test", transport=httpx.MockTransport(
            lambda request: httpx.Response(302, headers={"Location": "https://evil.test/"})), follow_redirects=False))
    assert client.get("/api/source-media/apple_photos", headers=AUTH).status_code == 503
