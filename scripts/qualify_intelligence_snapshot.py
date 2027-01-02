"""Exercise backup and isolated restore with a synthetic coordinated export."""
import argparse
import json
import sqlite3
import uuid
from pathlib import Path

from scripts.intelligence_snapshot import copy_snapshot, digest, inspect


def make_fixture(root):
    root.mkdir(mode=0o700)
    with sqlite3.connect(root / "catalog.sqlite") as db:
        db.execute("CREATE TABLE evidence (id INTEGER PRIMARY KEY, value TEXT)")
        db.executemany("INSERT INTO evidence(value) VALUES (?)", [("a",), ("b",), ("c",)])
    (root / "vectors.snapshot").write_bytes(b"synthetic vector snapshot")
    (root / "evidence.jsonl").write_text('{"synthetic":true}\n', encoding="utf-8")
    (root / "source-manifest.json").write_text('{"synthetic":true}', encoding="utf-8")
    files = [{"path": name, "role": role, "bytes": (root / name).stat().st_size,
              "sha256": digest(root / name)}
             for name, role in (("catalog.sqlite", "sqlite"), ("vectors.snapshot", "vector"),
                                ("evidence.jsonl", "evidence"), ("source-manifest.json", "manifest"))]
    (root / "manifest.json").write_text(json.dumps({"schema": 1, "generation": "synthetic-1",
        "consistency_method": "coordinated-frozen-export", "files": files}), encoding="utf-8")


def qualify(parent):
    parent = Path(parent)
    if not parent.is_dir():
        raise ValueError("Existing isolated parent required")
    root = parent / ("synthetic-qualification-" + uuid.uuid4().hex)
    root.mkdir(mode=0o700)
    make_fixture(root / "export")
    copy_snapshot(root / "export", root / "backup")
    result = copy_snapshot(root / "backup", root / "restore", restore=True)
    inspect(root / "restore", require_complete=True)
    with sqlite3.connect((root / "restore" / "catalog.sqlite").as_uri() + "?mode=ro&immutable=1",
                         uri=True) as db:
        if db.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] != 3:
            raise ValueError("Restored database query failed")
    return {**result, "synthetic_only": True, "sqlite_query_verified": True,
            "vector_payload": "opaque synthetic fixture"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--isolated-parent", required=True)
    args = parser.parse_args()
    print(json.dumps(qualify(Path(args.isolated_parent).resolve())))
