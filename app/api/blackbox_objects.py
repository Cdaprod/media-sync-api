"""Opt-in private, immutable playback objects. Never uses the public media tree."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import stat
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.config import Settings
from app.api.media import _resolve_range

router = APIRouter(prefix="/api/blackbox/v1", tags=["private BlackBox objects"])
SHA = re.compile(r"^[0-9a-f]{64}$")
STORE_ID = re.compile(r"^[A-Za-z0-9_-]{16,80}$")
MAX_ITEM = 256 * 1024**2
MAX_CHUNK = 4 * 1024**2
RESERVE = 5 * 1024**3
_verified: OrderedDict[tuple, bool] = OrderedDict()
import threading
_verify_lock = threading.Lock()


def fail(status: int, reason: str):
    raise HTTPException(status, reason, headers={"Cache-Control": "no-store"})


def _regular(path: Path):
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def _config(request: Request, scope: str):
    """Fail closed without a mounted, explicitly identified private volume."""
    root_text = os.getenv("BLACKBOX_OBJECT_ROOT", "")
    identity = os.getenv("BLACKBOX_OBJECT_STORE_ID", "")
    reader = os.getenv("BLACKBOX_OBJECT_READ_SHA256", "")
    writer = os.getenv("BLACKBOX_OBJECT_WRITE_SHA256", "")
    try:
        ceiling = int(os.getenv("BLACKBOX_OBJECT_MAX_BYTES", "0"))
    except ValueError:
        ceiling = 0
    if (not root_text or not STORE_ID.fullmatch(identity) or not SHA.fullmatch(reader)
            or not SHA.fullmatch(writer) or reader == writer or not 0 < ceiling <= 20 * 1024**3):
        fail(404, "Private object store disabled")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    supplied = hashlib.sha256(token.encode()).hexdigest() if scheme.lower() == "bearer" else ""
    if not hmac.compare_digest(supplied, reader if scope == "read" else writer):
        fail(401, "Valid scoped service credential required")
    root = Path(root_text)
    try:
        if not root.is_absolute() or root.resolve(strict=True) != root or not root.is_dir():
            fail(503, "Private volume unavailable")
        marker = root / ".blackbox-storage-id"
        if not _regular(marker) or not hmac.compare_digest(marker.read_text().strip(), identity):
            fail(503, "Private volume identity mismatch")
        # Existing media-sync routes can read registered source roots without
        # this service credential. Refuse overlap, including disabled sources.
        public = Settings().project_root.expanduser().resolve()
        roots = [public]
        registry = public / "_sources" / "sources.json"
        if registry.exists():
            entries = json.loads(registry.read_text())
            if not isinstance(entries, list):
                fail(503, "Source registry invalid")
            roots.extend(Path(e["root"]).expanduser().resolve() for e in entries)
        if any(root == p or root in p.parents or p in root.parents for p in roots):
            fail(503, "Private volume overlaps a public source")
        for name in ("objects", ".partial"):
            child = root / name
            if child.is_symlink() or (child.exists() and not child.is_dir()):
                fail(503, "Invalid private volume layout")
    except (OSError, ValueError, KeyError, TypeError):
        fail(503, "Private volume unavailable")
    return root, identity, ceiling


def _digest(value: str):
    if not SHA.fullmatch(value):
        fail(400, "Invalid object digest")
    return value


def _usage(root: Path):
    total = 0
    for directory, suffix in (("objects", ".mp4"), (".partial", ".part")):
        base = root / directory
        if not base.exists():
            continue
        for p in base.iterdir():
            if not SHA.fullmatch(p.name.removesuffix(suffix)) or not p.name.endswith(suffix) or not _regular(p):
                fail(503, "Invalid private volume layout")
            total += p.stat().st_size
    return total


@contextmanager
def _writer_lock(root: Path):
    # The service runs in Docker/Linux. Nonblocking flock also serializes
    # separate server processes sharing this volume.
    import fcntl
    fd = os.open(root / ".upload.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fail(409, "Another upload is active; retry")
        yield
    finally:
        os.close(fd)


def _open_verified(path: Path, digest: str):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        fail(404, "Object unavailable")
    except OSError:
        fail(503, "Object inaccessible")
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_ITEM:
            fail(503, "Invalid object")
        key = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, digest)
        with _verify_lock:
            known = key in _verified
            if known:
                _verified.move_to_end(key)
        if not known:
            h = hashlib.sha256()
            while block := os.read(fd, 1024 * 1024):
                h.update(block)
            if not hmac.compare_digest(h.hexdigest(), digest):
                fail(503, "Object integrity check failed")
            os.lseek(fd, 0, os.SEEK_SET)
            with _verify_lock:
                _verified[key] = True
                while len(_verified) > 256:
                    _verified.popitem(last=False)
        return fd, info.st_size
    except BaseException:
        os.close(fd)
        raise


@router.get("/capacity")
def capacity(request: Request):
    root, identity, ceiling = _config(request, "read")
    used, free = _usage(root), shutil.disk_usage(root).free
    return JSONResponse({"store_id": identity, "used_bytes": used, "ceiling_bytes": ceiling,
                         "free_bytes": free, "reserve_bytes": RESERVE,
                         "available_bytes": max(0, min(ceiling-used, free-RESERVE))},
                        headers={"Cache-Control": "no-store"})


@router.get("/uploads/{digest}")
def upload_status(digest: str, request: Request):
    root, identity, _ = _config(request, "write")
    digest = _digest(digest)
    final, partial = root / "objects" / (digest+".mp4"), root / ".partial" / (digest+".part")
    if _regular(final):
        fd, size = _open_verified(final, digest)
        os.close(fd)
        return {"store_id": identity, "offset": size, "complete": True}
    if partial.is_symlink():
        fail(503, "Invalid partial object")
    return {"store_id": identity, "offset": partial.stat().st_size if _regular(partial) else 0,
            "complete": False}


@router.put("/uploads/{digest}")
async def upload(digest: str, request: Request):
    root, identity, ceiling = _config(request, "write")
    digest = _digest(digest)
    try:
        offset = int(request.headers["upload-offset"])
        total = int(request.headers["upload-length"])
        length = int(request.headers["content-length"])
    except (KeyError, ValueError):
        fail(400, "Upload-Offset, Upload-Length and Content-Length required")
    if not (0 <= offset < total <= MAX_ITEM and 0 < length <= MAX_CHUNK and offset+length <= total):
        fail(400, "Invalid upload bounds")
    with _writer_lock(root):
        objects, partials = root / "objects", root / ".partial"
        objects.mkdir(mode=0o700, exist_ok=True)
        partials.mkdir(mode=0o700, exist_ok=True)
        final, partial = objects / (digest+".mp4"), partials / (digest+".part")
        if final.exists() or final.is_symlink():
            fd, size = _open_verified(final, digest)
            os.close(fd)
            if size != total:
                fail(409, "Object length differs")
            return {"store_id": identity, "offset": size, "complete": True}
        if partial.is_symlink() or (partial.exists() and not _regular(partial)):
            fail(503, "Invalid partial object")
        current = partial.stat().st_size if partial.exists() else 0
        if offset != current:
            raise HTTPException(409, "Resume at the reported offset",
                                headers={"Upload-Offset": str(current)})
        used = _usage(root)
        # Admit the entire remaining object, not just this chunk.
        remaining = total-current
        if used+remaining > ceiling or shutil.disk_usage(root).free-RESERVE < remaining:
            fail(507, "Private storage capacity or reserve reached")
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        written = 0
        try:
            with os.fdopen(fd, "ab") as out:
                async for chunk in request.stream():
                    if written+len(chunk) > length:
                        fail(400, "Upload exceeds declared length")
                    out.write(chunk)
                    written += len(chunk)
                out.flush()
                os.fsync(out.fileno())
        except OSError:
            fail(507, "Private storage write failed")
        if written != length:
            fail(400, "Incomplete upload; resume from reported offset")
        current += written
        if current == total:
            h = hashlib.sha256()
            with partial.open("rb") as inp:
                while block := inp.read(1024 * 1024):
                    h.update(block)
            if not hmac.compare_digest(h.hexdigest(), digest):
                partial.unlink()  # Only the unverified upload owned by this endpoint.
                fail(422, "Upload digest mismatch")
            os.replace(partial, final)
            for directory in (objects, partials):
                dfd = os.open(directory, os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
        return {"store_id": identity, "offset": current, "complete": current == total}


@router.api_route("/objects/{digest}", methods=["GET", "HEAD"])
def read_object(digest: str, request: Request):
    root, identity, _ = _config(request, "read")
    digest = _digest(digest)
    fd, size = _open_verified(root / "objects" / (digest+".mp4"), digest)
    etag = '"' + digest + '"'
    headers = {"Accept-Ranges": "bytes", "ETag": etag, "X-BlackBox-Store-ID": identity,
               "Cache-Control": "private, no-store"}
    if request.headers.get("if-none-match") == etag:
        os.close(fd)
        return Response(status_code=304, headers=headers)
    start, end, status = 0, size-1, 200
    value = request.headers.get("range")
    if value and request.headers.get("if-range", etag) == etag:
        try:
            start, end = _resolve_range(value, size)
            if start < 0 or end >= size or end < start:
                raise ValueError()
        except ValueError:
            os.close(fd)
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(end-start+1)
    if request.method == "HEAD":
        os.close(fd)
        return Response(status_code=status, headers=headers, media_type="video/mp4")

    def stream():
        try:
            os.lseek(fd, start, os.SEEK_SET)
            remaining = end-start+1
            while remaining:
                block = os.read(fd, min(256 * 1024, remaining))
                if not block:
                    break
                remaining -= len(block)
                yield block
        finally:
            os.close(fd)
    return StreamingResponse(stream(), status_code=status, headers=headers, media_type="video/mp4")
