"""Standalone, bounded sender for an owner-attested frozen intelligence export.

Run after scoped enrollment. The destination accepts writes only and seals the
inventory. No private paths, tokens or content hashes are printed.
"""
import argparse
import hashlib
import json
import os
import sqlite3
import ssl
import tempfile
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def discover():
    bases = [Path.home() / ".local/share", Path.home() / "Library/Application Support",
             Path.home() / "Library/Caches", Path(tempfile.gettempdir())]
    matches = set()
    for base in bases:
        if not base.is_dir():
            continue
        for child in base.iterdir():
            if (not child.name.lower().startswith(("blackbox", "intelligence", "media-store"))
                    or child.is_symlink() or not child.is_dir()):
                continue
            for parent, dirs, files in os.walk(child, followlinks=False):
                p = Path(parent)
                if len(p.relative_to(child).parts) > 4:
                    dirs[:] = []
                    continue
                dirs[:] = [d for d in dirs if not (p / d).is_symlink() and d not in {".git", ".venv", "node_modules"}]
                f = p / "manifest.json"
                if "manifest.json" not in files or f.is_symlink() or f.stat().st_size > 4 * 1024**2:
                    continue
                try:
                    m = json.loads(f.read_text(encoding="utf-8"))
                    roles = {e.get("role") for e in m.get("files", [])}
                    if (m.get("schema") == 1 and m.get("consistency_method") == "coordinated-frozen-export"
                            and {"sqlite", "vector", "evidence", "manifest"} <= roles
                            and sum(e.get("bytes", 0) for e in m["files"]) > 1024**2):
                        matches.add(p)
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
    if len(matches) != 1:
        raise ValueError("A unique coordinated export is required")
    return matches.pop()


def send(root, origin, state):
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.path not in ("", "/") or parsed.username or parsed.query or parsed.fragment:
        raise ValueError("HTTPS origin required")
    root, state = Path(root).resolve(), Path(state).expanduser()
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    entries = manifest["files"]
    if (manifest.get("schema") != 1 or not manifest.get("generation")
            or manifest.get("consistency_method") != "coordinated-frozen-export"
            or not 1 <= len(entries) <= 10000
            or not {"sqlite", "vector", "evidence", "manifest"} <= {e["role"] for e in entries}
            or sum(e["bytes"] for e in entries) + (root / "manifest.json").stat().st_size > 50 * 1024**3):
        raise ValueError("Invalid or oversized frozen export")
    paths = []
    for e in entries:
        rel = PurePosixPath(e["path"])
        if rel.is_absolute() or ".." in rel.parts or "\\" in e["path"] or str(rel) != e["path"]:
            raise ValueError("Invalid inventory path")
        path = root.joinpath(*rel.parts)
        if path.is_symlink() or root not in path.resolve().parents or path.stat().st_size != e["bytes"] or digest(path) != e["sha256"]:
            raise ValueError("Export changed")
        if e["role"] == "sqlite":
            with sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True) as db:
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Frozen SQLite integrity failed")
        paths.append(path)
    paths.append(root / "manifest.json")
    context = ssl.create_default_context(cafile=str(state / "ca.pem"))
    token = (state / "backup-token").read_text(encoding="ascii")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                         urllib.request.HTTPSHandler(context=context))
    auth = {"Authorization": "Bearer " + token}
    def request(path, method, data=None, headers=None):
        req = urllib.request.Request(origin.rstrip("/") + path, data=data, method=method, headers={**auth, **(headers or {})})
        with opener.open(req, timeout=120) as response:
            if response.status not in (200, 201):
                raise ValueError("Intake rejected request")
    for path in paths:
        sha = digest(path)
        try:
            request("/v1/blobs/" + sha, "HEAD")
            continue
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
        with path.open("rb") as stream:
            request("/v1/blobs/" + sha, "PUT", stream, {"Content-Length": str(path.stat().st_size)})
    request("/v1/seal", "POST", digest(paths[-1]).encode("ascii"))
    return {"sealed": True, "files": len(entries)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin", required=True)
    parser.add_argument("--directory", required=True)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--root")
    selection.add_argument("--discover-frozen", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(send(discover() if args.discover_frozen else args.root, args.origin, args.directory)))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        raise SystemExit("Private frozen export transfer failed. Inspect protected local evidence.")
