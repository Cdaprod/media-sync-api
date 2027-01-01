"""Read-only BlackBox publication client. This adapter never requests originals."""
from __future__ import annotations

import re
import ssl
import threading
import logging
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.background import BackgroundTask

ASSET = r"(?:[0-9a-f]{32}|[0-9a-f]{64})"
SHA = r"[0-9a-f]{64}"
STORE = r"[A-Za-z0-9_-]{16,80}"
MAX_JSON = 2 * 1024 * 1024


class PrivateUpstreamLogFilter(logging.Filter):
    def filter(self, record):
        return "/api/media/durable/" not in record.getMessage()


_http_log = logging.getLogger("httpx")
if not any(isinstance(f, PrivateUpstreamLogFilter) for f in _http_log.filters):
    _http_log.addFilter(PrivateUpstreamLogFilter())


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Representation(StrictModel):
    kind: str = Field(pattern="^canonical$")
    profile: str = Field(min_length=1, max_length=100)
    encoder: str = Field(min_length=1, max_length=100)
    digest: str = Field(pattern="^" + SHA + "$")
    size: int = Field(gt=0, le=256 * 1024**2)
    store_id: str = Field(pattern="^" + STORE + "$")


class Publication(StrictModel):
    asset_id: str = Field(pattern="^" + ASSET + "$")
    revision: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9._:-]+$")
    source: str = Field(pattern="^apple_photos$")
    title: str = Field(min_length=1, max_length=300)
    duration_seconds: float = Field(gt=0, allow_inf_nan=False)
    representation: Representation
    artwork_available: bool = False


class PublicationPage(StrictModel):
    items: list[Publication] = Field(max_length=100)
    next_cursor: str | None = Field(default=None, max_length=1000)


def byte_range(value: str, size: int) -> tuple[int, int]:
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", value)
    if not match or not any(match.groups()):
        raise ValueError
    first, last = match.groups()
    if first:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    else:
        if int(last) <= 0:
            raise ValueError
        start, end = max(0, size - int(last)), size - 1
    if not 0 <= start <= end < size:
        raise ValueError
    return start, end


class PhotoKitAdapter:
    name = "apple_photos"
    project = "Apple-Photos"

    def __init__(self, origin: str, token_file: Path, store_id: str, ca_file: Path | None = None):
        url = urlsplit(origin)
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.path not in ("", "/") or url.query or url.fragment or not re.fullmatch(STORE, store_id)):
            raise ValueError("PhotoKit origin must be an HTTPS service origin")
        self.origin = origin.rstrip("/")
        self.token_file = token_file
        self.store_id = store_id
        self.tls = ssl.create_default_context(cafile=str(ca_file) if ca_file else None)
        self.stream_slots = threading.BoundedSemaphore(16)
        self.metadata_slots = threading.BoundedSemaphore(16)

    def client(self) -> httpx.Client:
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
            if not token or len(token) > 4096 or any(c.isspace() for c in token):
                raise ValueError
        except (OSError, ValueError):
            raise HTTPException(503, "PhotoKit source is unavailable") from None
        return httpx.Client(base_url=self.origin, verify=self.tls, trust_env=False,
                            follow_redirects=False, timeout=httpx.Timeout(15, connect=5),
                            headers={"Authorization": "Bearer " + token, "Accept-Encoding": "identity"},
                            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8))

    def _json(self, path: str, params: dict, model):
        if not self.metadata_slots.acquire(blocking=False):
            raise HTTPException(429, "PhotoKit source is busy")
        try:
            with self.client() as client, client.stream("GET", path, params=params,
                                                       timeout=httpx.Timeout(3)) as response:
                if response.status_code == 404:
                    raise HTTPException(404, "Publication not found")
                if response.status_code != 200:
                    raise HTTPException(503, "PhotoKit source is unavailable")
                data = bytearray()
                for block in response.iter_bytes():
                    data.extend(block)
                    if len(data) > MAX_JSON:
                        raise ValueError
                result = model.model_validate_json(data)
                items = result.items if isinstance(result, PublicationPage) else [result]
                if any(item.representation.store_id != self.store_id for item in items):
                    raise ValueError("Unexpected store identity")
                return result
        except (httpx.HTTPError, ValidationError, ValueError):
            raise HTTPException(503, "Invalid or unavailable PhotoKit source") from None
        finally:
            self.metadata_slots.release()

    def page(self, *, cursor: str | None = None, limit: int = 50, query: str = "") -> PublicationPage:
        if not 1 <= limit <= 100 or len(query) > 300 or (cursor and len(cursor) > 1000):
            raise HTTPException(400, "Invalid publication page")
        params = {"limit": limit, "query": query}
        if cursor:
            params["cursor"] = cursor
        return self._json("/api/media/durable/publications", params, PublicationPage)

    def publication(self, asset_id: str, revision: str) -> Publication:
        if not re.fullmatch(ASSET, asset_id) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", revision):
            raise HTTPException(404, "Publication not found")
        item = self._json("/api/media/durable/publications/" + asset_id, {"revision": revision}, Publication)
        if item.asset_id != asset_id or item.revision != revision:
            raise HTTPException(503, "Publication identity mismatch")
        return item

    def row(self, item: Publication) -> dict:
        from urllib.parse import urlencode
        query = urlencode({"revision": item.revision})
        base = f"/api/source-media/{self.name}/{item.asset_id}"
        stream = f"{base}/video?{query}"
        return {"asset_id": item.asset_id, "asset_uuid": item.asset_id, "source": self.name,
                "project_source": self.name, "project_name": self.project,
                "relative_path": item.asset_id + ".mp4", "filename": item.title,
                "title": item.title, "size": item.representation.size, "media_type": "video",
                "revision": item.revision, "source_provenance": "apple_photos",
                "duration_seconds": item.duration_seconds,
                "representation": item.representation.model_dump(), "read_only": True,
                "stream_url": stream, "download_url": stream,
                "thumb_url": f"{base}/artwork?{query}" if item.artwork_available else None}

    def snapshot(self, project: str | None = None):
        if project not in (None, self.project):
            return [], []
        page = self.page()
        projects = [{"name": self.project, "source": self.name, "source_accessible": True,
                     "index_exists": True, "upload_url": "", "instructions": "Read-only canonical publications."}]
        return projects, [self.row(item) for item in page.items]

    def available(self):
        try:
            self.page(limit=1)
            return True
        except HTTPException:
            return False

    def video(self, request: Request, asset_id: str, revision: str):
        item = self.publication(asset_id, revision)
        size, digest = item.representation.size, item.representation.digest
        etag = '"' + digest + '"'
        headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store",
                   "ETag": etag, "Content-Length": str(size)}
        start, end, status = 0, size - 1, 200
        value = request.headers.get("range") if request.method == "GET" else None
        if value and request.headers.get("if-range", etag) == etag:
            try:
                start, end = byte_range(value, size)
            except ValueError:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}", "Cache-Control": "private, no-store"})
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            headers["Content-Length"] = str(end - start + 1)
        upstream_headers = {}
        if status == 206:
            upstream_headers["Range"] = f"bytes={start}-{end}"
            upstream_headers["If-Range"] = etag
        if not self.stream_slots.acquire(blocking=False):
            raise HTTPException(429, "PhotoKit playback is busy")
        try:
            client = self.client()
        except BaseException:
            self.stream_slots.release()
            raise
        response = None
        try:
            req = client.build_request(request.method, f"/api/media/durable/{asset_id}/video",
                                       params={"revision": revision}, headers=upstream_headers)
            response = client.send(req, stream=True)
            if (response.status_code != status or response.headers.get("etag") != etag
                    or response.headers.get("content-encoding", "identity") != "identity"
                    or response.headers.get("content-length") != headers["Content-Length"]
                    or (status == 206 and response.headers.get("content-range") != headers["Content-Range"])):
                raise HTTPException(503, "Invalid PhotoKit playback response")
        except (httpx.HTTPError, HTTPException):
            if response is not None:
                response.close()
            client.close()
            self.stream_slots.release()
            raise HTTPException(503, "PhotoKit playback is unavailable") from None

        close_lock = threading.Lock()
        closed = False

        def close():
            nonlocal closed
            with close_lock:
                if closed:
                    return
                closed = True
            response.close()
            client.close()
            self.stream_slots.release()

        if request.method == "HEAD":
            close()
            return Response(status_code=status, headers=headers, media_type="video/mp4")

        def chunks():
            remaining = end - start + 1
            try:
                for block in response.iter_raw():
                    if len(block) > remaining:
                        raise OSError("Invalid playback length")
                    remaining -= len(block)
                    yield block
                if remaining:
                    raise OSError("Incomplete playback")
            finally:
                close()

        return StreamingResponse(chunks(), status_code=status, headers=headers, media_type="video/mp4",
                                 background=BackgroundTask(close))

    def artwork(self, asset_id: str, revision: str):
        item = self.publication(asset_id, revision)
        if not item.artwork_available:
            raise HTTPException(404, "Cached artwork unavailable")
        try:
            with self.client() as client, client.stream(
                "GET", f"/api/media/durable/{asset_id}/artwork", params={"revision": revision}
            ) as response:
                if response.status_code != 200 or response.headers.get("content-type", "").split(";")[0] != "image/jpeg":
                    raise ValueError
                data = bytearray()
                for block in response.iter_bytes():
                    data.extend(block)
                    if len(data) > 2 * 1024**2:
                        raise ValueError
                if not data.startswith(b"\xff\xd8"):
                    raise ValueError
                return Response(bytes(data), media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, "Cached artwork unavailable") from None
