"""Opt-in private, immutable playback objects. Never uses the public media tree."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import stat
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.background import BackgroundTask

from app.config import Settings
from app.api.media import _resolve_range
from app.blackbox_telemetry import aggregates

router = APIRouter(prefix="/api/blackbox/v1", tags=["private BlackBox objects"])
SHA = re.compile(r"^[0-9a-f]{64}$")
STORE_ID = re.compile(r"^[A-Za-z0-9_-]{16,80}$")
MAX_ITEM = 256 * 1024**2
MAX_CHUNK = 4 * 1024**2
RESERVE = 5 * 1024**3
_verified: OrderedDict[tuple, bool] = OrderedDict()
_verify_lock = threading.Lock()
_read_slots = threading.BoundedSemaphore(16)
UPLOAD_TIMEOUT = 30
UPLOAD_DEADLINE = 120


class PrivateAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and str(args[2]).startswith(("/api/blackbox/", "/api/blackbox-files/")):
            record.args = (*args[:2], "/api/blackbox/[redacted]", *args[3:])
        elif isinstance(args, tuple) and len(args) >= 3 and (
            str(args[2]).startswith("/api/source-media/")
            or "source=apple_photos" in str(args[2])
            or str(args[2]).startswith("/api/projects/Apple-Photos/")
        ):
            record.args = (*args[:2], "/api/[private-source]", *args[3:])
        return True


def redact_private_access_logs():
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, PrivateAccessFilter) for f in access.filters):
        access.addFilter(PrivateAccessFilter())


def fail(status: int, reason: str):
    raise HTTPException(status, reason, headers={"Cache-Control": "no-store"})


def _regular(path: Path):
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def _is_mountpoint(root: Path) -> bool:
    """Linux bind mounts may share st_dev with their parent."""
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as mounts:
            for line in mounts:
                fields = line.split()
                if len(fields) < 6:
                    continue
                point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4])
                if point == str(root):
                    return True
    except OSError:
        pass
    return False


def _credentials():
    """Read an atomically replaced credential policy on every request."""
    filename = os.getenv("BLACKBOX_OBJECT_CREDENTIAL_FILE")
    if filename:
        try:
            path = Path(filename)
            if not _regular(path) or path.stat().st_size > 16384:
                return (), ()
            policy = json.loads(path.read_text(encoding="utf-8"))
            readers, writers = policy["read"], policy["write"]
            if (not isinstance(readers, list) or not isinstance(writers, list)
                    or not 0 < len(readers) <= 4 or not 0 < len(writers) <= 4
                    or not all(isinstance(v, str) and SHA.fullmatch(v) for v in readers + writers)
                    or set(readers) & set(writers)):
                return (), ()
            return tuple(readers), tuple(writers)
        except (OSError, ValueError, KeyError, TypeError):
            return (), ()
    reader = os.getenv("BLACKBOX_OBJECT_READ_SHA256", "")
    writer = os.getenv("BLACKBOX_OBJECT_WRITE_SHA256", "")
    if not SHA.fullmatch(reader) or not SHA.fullmatch(writer) or reader == writer:
        return (), ()
    return (reader,), (writer,)


def _reserve():
    try:
        value = int(os.getenv("BLACKBOX_OBJECT_RESERVE_BYTES", str(RESERVE)))
        return value if 0 <= value <= 2**63 - 1 else None
    except ValueError:
        return None


def _max_item():
    try:
        value = int(os.getenv("BLACKBOX_OBJECT_MAX_ITEM_BYTES", str(MAX_ITEM)))
        return value if 0 < value <= 20 * 1024**3 else None
    except ValueError:
        return None


def _config(request: Request, scope: str):
    """Fail closed without a mounted, explicitly identified private volume."""
    root_text = os.getenv("BLACKBOX_OBJECT_ROOT", "")
    identity = os.getenv("BLACKBOX_OBJECT_STORE_ID", "")
    readers, writers = _credentials()
    reserve = _reserve()
    try:
        ceiling = int(os.getenv("BLACKBOX_OBJECT_MAX_BYTES", "0"))
    except ValueError:
        ceiling = 0
    if (not root_text or not STORE_ID.fullmatch(identity) or not readers or not writers
            or reserve is None or _max_item() is None or not 0 < ceiling <= 20 * 1024**3):
        fail(404, "Private object store disabled")
    # Only a direct TLS connection or a trusted ASGI proxy may set this scheme.
    if request.scope.get("scheme") != "https":
        fail(403, "TLS required")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    supplied = hashlib.sha256(token.encode()).hexdigest() if scheme.lower() == "bearer" else ""
    if not any(hmac.compare_digest(supplied, digest) for digest in (readers if scope == "read" else writers)):
        fail(401, "Valid scoped service credential required")
    root = Path(root_text)
    try:
        if (not root.is_absolute() or root.resolve(strict=True) != root or not root.is_dir()
                or not _is_mountpoint(root)):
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
        for name in ("objects", ".partial", ".sessions", ".quarantine"):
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
    for directory, suffix in (("objects", ".mp4"), (".partial", ".part"), (".sessions", ".json")):
        base = root / directory
        if not base.exists():
            continue
        for p in base.iterdir():
            if not SHA.fullmatch(p.name.removesuffix(suffix)) or not p.name.endswith(suffix) or not _regular(p):
                fail(503, "Invalid private volume layout")
            total += p.stat().st_size
    quarantine = root / ".quarantine"
    if quarantine.exists():
        for path in quarantine.iterdir():
            if not re.fullmatch(r"[0-9a-f]{64}-[0-9a-f]{32}\.(part|json)", path.name) or not _regular(path):
                fail(503, "Invalid quarantine layout")
            total += path.stat().st_size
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
            raise HTTPException(409, "Another upload is active; retry",
                                headers={"Retry-After": "1", "Cache-Control": "no-store"})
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
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _max_item():
            fail(503, "Invalid object")
        key = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, digest)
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
            after = os.fstat(fd)
            if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (info.st_size, info.st_mtime_ns, info.st_ctime_ns):
                fail(503, "Object changed during verification")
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
    reserve = _reserve()
    allocated = 0
    for directory in ("objects", ".partial", ".sessions", ".quarantine"):
        base = root / directory
        if base.exists():
            for path in base.iterdir():
                info = path.stat()
                allocated += getattr(info, "st_blocks", 0) * 512
    reserved = _reserved(root)
    available = max(0, min(ceiling-used, free-reserve) - reserved)
    pressure = "full" if not available else "high" if available <= ceiling // 10 else "normal"
    return JSONResponse({"store_id": identity, "used_bytes": used, "logical_bytes": used,
                         "allocated_bytes_estimate": allocated, "ceiling_bytes": ceiling,
                         "max_object_bytes": _max_item(),
                         "reserved_bytes": reserved,
                         "free_bytes": free, "reserve_bytes": reserve,
                         "pressure": pressure,
                         "available_bytes": available},
                        headers={"Cache-Control": "no-store"})


@router.get("/metrics")
def metrics(request: Request):
    _config(request, "read")
    return JSONResponse(aggregates.snapshot(), headers={"Cache-Control": "private, no-store"})


def _sync_directory(path: Path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _session(root: Path, digest: str):
    path = root / ".sessions" / (digest + ".json")
    if path.is_symlink() or (path.exists() and not _regular(path)):
        fail(503, "Invalid upload session")
    if not path.exists():
        return path, None
    try:
        total = json.loads(path.read_text(encoding="utf-8"))["length"]
        if type(total) is not int or not 0 < total <= _max_item():
            raise ValueError()
        return path, total
    except (OSError, ValueError, KeyError, TypeError):
        fail(503, "Invalid upload session")


def _reserved(root: Path, exclude: str | None = None):
    sessions = root / ".sessions"
    if not sessions.exists():
        return 0
    total = 0
    for path in sessions.iterdir():
        digest = path.stem
        if not SHA.fullmatch(digest) or path.suffix != ".json" or not _regular(path):
            fail(503, "Invalid upload session")
        if digest == exclude or _regular(root / "objects" / (digest + ".mp4")):
            continue
        _, length = _session(root, digest)
        partial = root / ".partial" / (digest + ".part")
        if partial.is_symlink() or (partial.exists() and not _regular(partial)):
            fail(503, "Invalid partial object")
        size = partial.stat().st_size if partial.exists() else 0
        if length is None or size > length:
            fail(503, "Inconsistent upload session")
        total += length - size
    return total


def _publish(root: Path, digest: str, partial: Path, final: Path, session: Path):
    h = hashlib.sha256()
    with partial.open("rb") as inp:
        while block := inp.read(1024 * 1024):
            h.update(block)
    if not hmac.compare_digest(h.hexdigest(), digest):
        # Preserve failed bytes for inspection and allow a clean retry.
        quarantine = root / ".quarantine"
        quarantine.mkdir(mode=0o700, exist_ok=True)
        name = digest + "-" + uuid.uuid4().hex
        os.replace(partial, quarantine / (name + ".part"))
        if session.exists():
            os.replace(session, quarantine / (name + ".json"))
        for directory in (quarantine, partial.parent, session.parent):
            _sync_directory(directory)
        fail(422, "Upload digest mismatch")
    if final.exists() or final.is_symlink():
        fail(409, "Object already published")
    os.replace(partial, final)
    _sync_directory(final.parent)
    _sync_directory(partial.parent)
    session.unlink(missing_ok=True)
    _sync_directory(session.parent)


@router.get("/uploads/{digest}")
def upload_status(digest: str, request: Request):
    root, identity, _ = _config(request, "write")
    digest = _digest(digest)
    final, partial = root / "objects" / (digest+".mp4"), root / ".partial" / (digest+".part")
    if final.is_symlink() or (final.exists() and not _regular(final)):
        fail(503, "Invalid object")
    if _regular(final):
        fd, size = _open_verified(final, digest)
        os.close(fd)
        return {"store_id": identity, "offset": size, "complete": True}
    if partial.is_symlink() or (partial.exists() and not _regular(partial)):
        fail(503, "Invalid partial object")
    session, total = _session(root, digest)
    size = partial.stat().st_size if _regular(partial) else 0
    if size and total is None or total is not None and size > total:
        fail(503, "Inconsistent upload session")
    if total is not None and size == total:
        with _writer_lock(root):
            # Recheck after taking the lock in case another request completed.
            if _regular(final):
                fd, size = _open_verified(final, digest)
                os.close(fd)
            else:
                _publish(root, digest, partial, final, session)
        return {"store_id": identity, "offset": size, "complete": True}
    return {"store_id": identity, "offset": size,
            "complete": False}


async def _bounded_stream(request: Request):
    iterator = request.stream().__aiter__()
    deadline = time.monotonic() + UPLOAD_DEADLINE
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            fail(408, "Upload timed out")
        try:
            chunk = await asyncio.wait_for(anext(iterator), min(UPLOAD_TIMEOUT, remaining))
        except StopAsyncIteration:
            return
        except TimeoutError:
            fail(408, "Upload timed out")
        yield chunk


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
    if not (0 <= offset < total <= _max_item() and 0 < length <= MAX_CHUNK and offset+length <= total):
        fail(400, "Invalid upload bounds")
    with _writer_lock(root):
        objects, partials = root / "objects", root / ".partial"
        objects.mkdir(mode=0o700, exist_ok=True)
        partials.mkdir(mode=0o700, exist_ok=True)
        (root / ".sessions").mkdir(mode=0o700, exist_ok=True)
        final, partial = objects / (digest+".mp4"), partials / (digest+".part")
        if final.exists() or final.is_symlink():
            fd, size = await run_in_threadpool(_open_verified, final, digest)
            os.close(fd)
            if size != total:
                fail(409, "Object length differs")
            return {"store_id": identity, "offset": size, "complete": True}
        if partial.is_symlink() or (partial.exists() and not _regular(partial)):
            fail(503, "Invalid partial object")
        current = partial.stat().st_size if partial.exists() else 0
        session, declared = _session(root, digest)
        if declared is not None and declared != total:
            fail(409, "Upload length differs")
        if current and declared is None:
            fail(503, "Inconsistent upload session")
        if offset != current:
            raise HTTPException(409, "Resume at the reported offset",
                                headers={"Upload-Offset": str(current)})
        used = _usage(root)
        # Admit the entire remaining object, not just this chunk.
        remaining = total-current
        overhead = 128 if declared is None else 0
        reserved = _reserved(root, exclude=digest)
        if (used+reserved+remaining+overhead > ceiling
                or shutil.disk_usage(root).free-_reserve() < reserved+remaining+overhead):
            fail(507, "Private storage capacity or reserve reached")
        if declared is None:
            with session.open("x", encoding="utf-8") as out:
                json.dump({"length": total}, out)
                out.flush()
                os.fsync(out.fileno())
            _sync_directory(session.parent)
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        written = 0
        try:
            with os.fdopen(fd, "ab") as out:
                async for chunk in _bounded_stream(request):
                    if written+len(chunk) > length:
                        fail(400, "Upload exceeds declared length")
                    out.write(chunk)
                    written += len(chunk)
                out.flush()
                os.fsync(out.fileno())
        except ClientDisconnect:
            fail(408, "Upload interrupted; query the resume offset")
        except OSError:
            fail(507, "Private storage write failed")
        if written != length:
            fail(400, "Incomplete upload; resume from reported offset")
        current += written
        if current == total:
            await run_in_threadpool(_publish, root, digest, partial, final, session)
        return {"store_id": identity, "offset": current, "complete": current == total}


@router.api_route("/objects/{digest}", methods=["GET", "HEAD"])
def read_object(digest: str, request: Request):
    if not _read_slots.acquire(blocking=False):
        fail(429, "Reader capacity reached")
    try:
        response = _read_object(digest, request)
    except BaseException:
        _read_slots.release()
        raise
    if not isinstance(response, StreamingResponse):
        _read_slots.release()
        return response
    iterator = response.body_iterator
    released = False
    def release():
        nonlocal released
        if not released:
            released = True
            response._close_private_fd()
            _read_slots.release()
    async def bounded():
        try:
            async for chunk in iterator:
                yield chunk
        finally:
            release()
    response.body_iterator = bounded()
    response.background = BackgroundTask(release)
    return response


def _read_object(digest: str, request: Request):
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
    if request.method == "GET" and value and request.headers.get("if-range", etag) == etag:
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

    closed = False
    close_lock = threading.Lock()
    def close_fd():
        nonlocal closed
        with close_lock:
            if not closed:
                closed = True
                os.close(fd)

    def stream():
        try:
            os.lseek(fd, start, os.SEEK_SET)
            remaining = end-start+1
            while remaining:
                block = os.read(fd, min(256 * 1024, remaining))
                if not block:
                    raise OSError("Object truncated")
                remaining -= len(block)
                yield block
        finally:
            close_fd()
    response = StreamingResponse(stream(), status_code=status, headers=headers, media_type="video/mp4")
    response._close_private_fd = close_fd
    return response
