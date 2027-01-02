"""Copy and restore declared, frozen intelligence snapshots into new directories.

This tool never opens the authoritative database for writing. A coordinated
export and its generation manifest must be produced by the owning system.
Hash verification cannot establish that independent exports were coordinated.
"""
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import stat
from pathlib import Path, PurePosixPath

ROLES = {"sqlite", "vector", "evidence", "manifest", "other"}


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def is_link(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def safe_root(path):
    absolute = Path(os.path.abspath(path))
    for parent in (absolute, *absolute.parents):
        if parent.exists() and is_link(parent):
            raise ValueError("Linked paths are not permitted")
    return absolute


def inspect(root, require_complete=False):
    root = safe_root(root)
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file() or is_link(manifest_path):
        raise ValueError("Snapshot manifest required")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (manifest.get("schema") != 1 or not isinstance(manifest.get("generation"), str)
            or not manifest["generation"] or manifest.get("consistency_method") != "coordinated-frozen-export"
            or not isinstance(manifest.get("files"), list) or not manifest["files"]):
        raise ValueError("Coordinated frozen export required")
    if not {"sqlite", "vector", "evidence", "manifest"} <= {e.get("role") for e in manifest["files"]}:
        raise ValueError("Incomplete intelligence snapshot")
    if require_complete:
        receipt = json.loads((root / "COMPLETE.json").read_text(encoding="utf-8"))
        if receipt.get("manifest_sha256") != digest(manifest_path):
            raise ValueError("Completion receipt mismatch")
    listed = set()
    total = 0
    for entry in manifest["files"]:
        name = entry["path"]
        rel = PurePosixPath(name)
        if (not name or rel.is_absolute() or ".." in rel.parts or "\\" in name or ":" in name
                or str(rel) != name or name in {"manifest.json", "COMPLETE.json"}
                or name in listed or entry.get("role") not in ROLES):
            raise ValueError("Invalid snapshot entry")
        listed.add(name)
        path = root.joinpath(*rel.parts)
        if any(is_link(p) for p in (path, *path.parents) if p != root and root in p.parents):
            raise ValueError("Linked snapshot entry")
        if not path.is_file() or path.stat().st_size != entry["bytes"] or digest(path) != entry["sha256"]:
            raise ValueError("Snapshot integrity mismatch")
        if name.endswith(("-wal", "-shm", "-journal")):
            raise ValueError("Live SQLite sidecar is not a frozen export")
        if entry["role"] == "sqlite":
            with path.open("rb") as stream:
                if stream.read(16) != b"SQLite format 3\x00":
                    raise ValueError("Invalid SQLite file")
            uri = path.as_uri() + "?mode=ro&immutable=1"
            with sqlite3.connect(uri, uri=True) as db:
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("SQLite integrity check failed")
        total += entry["bytes"]
    actual = set()
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            if is_link(Path(parent) / name):
                raise ValueError("Linked snapshot entry")
        for name in files:
            relative = (Path(parent) / name).relative_to(root).as_posix()
            if relative not in {"manifest.json", "COMPLETE.json"}:
                actual.add(relative)
    if actual != listed:
        raise ValueError("Snapshot inventory mismatch")
    return manifest, total


def copy_snapshot(source, destination, restore=False, reserve_bytes=0):
    source, destination = safe_root(source), safe_root(destination)
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError("Source and destination must be disjoint")
    manifest, total = inspect(source, require_complete=restore)
    if reserve_bytes < 0 or shutil.disk_usage(destination.parent).free - total - 1024**2 < reserve_bytes:
        raise ValueError("Insufficient backup capacity")
    # Exclusive creation leaves interrupted copies visible for reconciliation.
    destination.mkdir(mode=0o700, parents=False, exist_ok=False)
    for entry in manifest["files"]:
        rel = PurePosixPath(entry["path"])
        target = destination.joinpath(*rel.parts)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (source.joinpath(*rel.parts)).open("rb") as src, target.open("xb") as out:
            shutil.copyfileobj(src, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
    with (destination / "manifest.json").open("xb") as out:
        out.write((source / "manifest.json").read_bytes())
        out.flush()
        os.fsync(out.fileno())
    inspect(source, require_complete=restore)
    inspect(destination)
    receipt = {"schema": 1, "manifest_sha256": digest(destination / "manifest.json"),
               "files": len(manifest["files"]), "bytes": total}
    with (destination / "COMPLETE.json").open("x", encoding="utf-8") as out:
        json.dump(receipt, out)
        out.flush()
        os.fsync(out.fileno())
    inspect(destination, require_complete=True)
    return {"verified": True, "files": len(manifest["files"]), "bytes": total,
            "sqlite_integrity_checked": sum(e["role"] == "sqlite" for e in manifest["files"])}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("verify", "copy", "restore"))
    parser.add_argument("source")
    parser.add_argument("destination", nargs="?")
    parser.add_argument("--reserve-bytes", type=int, default=0)
    args = parser.parse_args()
    if args.action == "verify":
        manifest, total = inspect(args.source, require_complete=True)
        result = {"verified": True, "files": len(manifest["files"]), "bytes": total}
    else:
        if not args.destination:
            parser.error("destination required")
        result = copy_snapshot(args.source, args.destination, restore=args.action == "restore",
                               reserve_bytes=args.reserve_bytes)
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, sqlite3.Error):
        raise SystemExit("Snapshot qualification failed. Inspect protected local evidence.")
