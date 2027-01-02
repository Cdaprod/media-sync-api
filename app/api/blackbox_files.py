"""Private, read-only filesystem source for BlackBox. No media is copied."""
from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
import re
import stat
import subprocess
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from starlette.background import BackgroundTask

router = APIRouter(prefix="/api/blackbox-files/v1")
VIDEO = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm"}
HEX = re.compile(r"[0-9a-f]{64}")
SOURCE = re.compile(r"[A-Za-z0-9_-]{16,80}")
BLOCK = 256 * 1024
_slots = threading.BoundedSemaphore(16)


def signature(s):
    # Windows path.stat and fstat can report different creation timestamps.
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, None if os.name == "nt" else s.st_ctime_ns)


def available_artwork(path):
    try:
        return path.resolve(strict=True) == path.absolute() and path.is_file() and path.stat().st_size <= 2 * 1024**2
    except OSError:
        return False


def authorize(request):
    if request.url.scheme != "https":
        raise HTTPException(403, "TLS required")
    try:
        path = Path(os.environ["BLACKBOX_FILES_CREDENTIAL_FILE"])
        if not path.is_file() or path.stat().st_size > 128:
            raise ValueError
        expected = path.read_text(encoding="ascii").strip()
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if not HEX.fullmatch(expected) or scheme.lower() != "bearer" or not 1 <= len(token) <= 4096:
            raise ValueError
        if not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), expected):
            raise ValueError
    except (KeyError, OSError, UnicodeError, ValueError):
        raise HTTPException(401, "Filesystem source access required") from None


def inspect_video(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,matroska,webm,avi", "-show_entries",
         "stream=codec_type,codec_name,width,height:format=duration", "-of", "json", "-i", str(path)],
        capture_output=True, timeout=20, check=True,
    )
    if len(result.stdout) > 65536:
        raise ValueError("Probe output exceeded limit")
    data = json.loads(result.stdout)
    video = next(s for s in data["streams"] if s.get("codec_type") == "video")
    duration = float(data["format"]["duration"])
    if not 0 < duration < 10**9 or not video.get("width") or not video.get("height"):
        raise ValueError("Invalid video")
    return {"duration_seconds": duration, "codec": video.get("codec_name", "unknown"),
            "width": video["width"], "height": video["height"]}


class FilesInventory:
    """An ephemeral view of existing files and indexes, refreshed in one worker."""
    def __init__(self, root, source_id, *, require_mount=True, clock=time.monotonic):
        self.root = Path(root)
        if not SOURCE.fullmatch(source_id):
            raise ValueError("Invalid source identity")
        self.source_id = source_id
        self.require_mount = require_mount
        self.clock = clock
        self.lock = threading.Lock()
        self.records = None
        self.verified = {}
        self.seen = {}
        self.last_scan = float("-inf")
        self.running = False
        self.failed = False

    def mounted(self):
        return self.root.is_dir() and (not self.require_mount or os.path.ismount(self.root))

    def identity(self, relative):
        return hashlib.sha256((self.source_id + "\0" + relative).encode()).hexdigest()

    def scan(self):
        found, seen, verified = {}, {}, {}
        try:
            if not self.mounted():
                raise OSError("Source mount unavailable")
            for project in sorted(self.root.iterdir()):
                if project.is_symlink() or not project.is_dir() or project.name.startswith(("_", ".")):
                    continue
                index = {}
                try:
                    entries = json.loads((project / "index.json").read_text(encoding="utf-8"))["files"]
                    index = {e["relative_path"]: e for e in entries if isinstance(e, dict)
                             and isinstance(e.get("relative_path"), str)}
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                ingest = project / "ingest" / "originals"
                if not ingest.is_dir() or ingest.is_symlink() or (project / "ingest").is_symlink():
                    continue
                for base, dirs, names in os.walk(ingest, followlinks=False):
                    base = Path(base)
                    dirs[:] = [d for d in dirs if not d.startswith(("_", "."))
                               and d.lower() not in ("cache", "exports", "proxies", "thumbnails")
                               and not (base / d).is_symlink()]
                    for name in names:
                        path = base / name
                        if path.suffix.lower() not in VIDEO or name.startswith((".", "~")) or path.is_symlink():
                            continue
                        try:
                            s = path.stat()
                            if not stat.S_ISREG(s.st_mode) or s.st_size <= 0:
                                continue
                            relative = path.relative_to(self.root).as_posix()
                            local = path.relative_to(project).as_posix()
                            sig = signature(s)
                            asset_id = self.identity(relative)
                            now = self.clock()
                            prior = self.seen.get(asset_id)
                            first = prior[1] if prior and prior[0] == sig else now
                            seen[asset_id] = (sig, first)
                            cached = self.verified.get(asset_id)
                            # New files must remain unchanged for at least 30 seconds.
                            expected = index.get(local, {}).get("sha256")
                            if (not cached or cached[0] != sig) and not expected and now - first < 30:
                                continue
                            if cached and cached[0] == sig:
                                item = cached[1]
                            else:
                                with path.open("rb") as stream:
                                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                                if expected and expected != digest:
                                    # A changed indexed file must settle before its new revision is admitted.
                                    if now - first < 30:
                                        continue
                                info = inspect_video(path)
                                if signature(path.stat()) != sig:
                                    continue
                                artwork = project / "ingest" / "thumbnails" / (digest + ".jpg")
                                item = {"asset_id": asset_id, "revision": digest, "size_bytes": s.st_size,
                                        "filename": name, "project": project.name, "media_type": "video",
                                        "artwork_available": available_artwork(artwork), **info}
                            artwork = project / "ingest" / "thumbnails" / (item["revision"] + ".jpg")
                            item = {**item, "artwork_available": available_artwork(artwork)}
                            verified[asset_id] = (sig, item)
                            found[asset_id] = (path, sig, item, project)
                        except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError):
                            continue
            with self.lock:
                self.records, self.verified, self.seen = found, verified, seen
                self.failed = False
        except OSError:
            with self.lock:
                self.records, self.failed = None, True
        finally:
            with self.lock:
                self.last_scan, self.running = self.clock(), False

    def snapshot(self):
        if not self.mounted():
            raise HTTPException(503, "Filesystem source unavailable")
        with self.lock:
            if not self.running and self.clock() - self.last_scan >= 30:
                self.running = True
                threading.Thread(target=self.scan, daemon=True, name="blackbox-files-scan").start()
            if self.records is None or self.failed:
                raise HTTPException(503, "Filesystem inventory preparing")
            return dict(self.records)


_inventory = None
_inventory_lock = threading.Lock()


def inventory():
    global _inventory
    with _inventory_lock:
        if _inventory is None:
            try:
                _inventory = FilesInventory(os.environ["BLACKBOX_FILES_ROOT"], os.environ["BLACKBOX_FILES_SOURCE_ID"])
            except (KeyError, ValueError):
                raise HTTPException(503, "Filesystem source not configured") from None
        return _inventory


@router.get("/assets")
def assets(request: Request, offset: int = 0, limit: int = 50, query: str = ""):
    authorize(request)
    if offset < 0 or not 1 <= limit <= 100 or len(query) > 300:
        raise HTTPException(400, "Invalid page")
    store = inventory()
    rows = [r[2] for r in store.snapshot().values() if query.casefold() in r[2]["filename"].casefold()]
    rows.sort(key=lambda row: row["asset_id"])
    return {"source_id": store.source_id, "assets": rows[offset:offset + limit],
            "next_offset": offset + limit if offset + limit < len(rows) else None, "total": len(rows)}


def record(asset_id, revision):
    if not HEX.fullmatch(asset_id) or not HEX.fullmatch(revision):
        raise HTTPException(404, "Source asset not found")
    entry = inventory().snapshot().get(asset_id)
    if not entry or entry[2]["revision"] != revision:
        raise HTTPException(409, "Source revision unavailable")
    path, sig, item, project = entry
    try:
        if path.is_symlink() or signature(path.stat()) != sig:
            raise OSError
    except OSError:
        raise HTTPException(409, "Source revision changed") from None
    return path, sig, item, project


@router.get("/assets/{asset_id}")
def asset(request: Request, asset_id: str, revision: str):
    authorize(request)
    return {**record(asset_id, revision)[2], "source_id": inventory().source_id}


@router.api_route("/assets/{asset_id}/content", methods=["HEAD", "GET"])
def content(request: Request, asset_id: str, revision: str):
    authorize(request)
    path, sig, item, _ = record(asset_id, revision)
    size, etag = item["size_bytes"], '"' + revision + '"'
    headers = {"ETag": etag, "Accept-Ranges": "bytes", "Cache-Control": "private, no-store",
               "X-BlackBox-Files-Source-ID": inventory().source_id}
    start, end, status = 0, size - 1, 200
    value = request.headers.get("range") if request.method == "GET" else None
    if value and request.headers.get("if-range", etag) == etag:
        from app.api.media import _resolve_range
        try:
            if len(value) > 100:
                raise ValueError
            start, end = _resolve_range(value, size)
        except ValueError:
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(end - start + 1)
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if request.method == "HEAD":
        return Response(headers=headers, media_type=media_type)
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, "Filesystem source busy")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        stream = os.fdopen(fd, "rb")
        if signature(os.fstat(stream.fileno())) != sig:
            stream.close()
            raise OSError
    except OSError:
        _slots.release()
        raise HTTPException(409, "Source changed") from None
    closed, lock = False, threading.Lock()

    def close():
        nonlocal closed
        with lock:
            if closed:
                return
            closed = True
            stream.close()
            _slots.release()

    def chunks():
        try:
            stream.seek(start)
            remaining = end - start + 1
            while remaining:
                block = stream.read(min(BLOCK, remaining))
                if not block:
                    raise OSError("Source truncated")
                remaining -= len(block)
                yield block
        finally:
            close()

    return StreamingResponse(chunks(), status_code=status, headers=headers, media_type=media_type,
                             background=BackgroundTask(close))


@router.get("/assets/{asset_id}/artwork")
def artwork(request: Request, asset_id: str, revision: str):
    authorize(request)
    _, _, item, project = record(asset_id, revision)
    path = project / "ingest" / "thumbnails" / (revision + ".jpg")
    if not item["artwork_available"] or not available_artwork(path):
        raise HTTPException(404, "Artwork unavailable")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise HTTPException(404, "Artwork unavailable")
        data = stream.read(2 * 1024**2 + 1)
    if len(data) > 2 * 1024**2 or not data.startswith(b"\xff\xd8"):
        raise HTTPException(404, "Artwork unavailable")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, no-store",
                    "X-BlackBox-Files-Source-ID": inventory().source_id})
