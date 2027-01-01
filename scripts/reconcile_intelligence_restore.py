"""Read-only reconciliation of an isolated Qdrant and frozen SQLite restore.

Run inside the isolated Qdrant network namespace with both export and restore
mounted read-only. Output contains aggregate counts only.
"""
import argparse
import hashlib
import json
import math
import sqlite3
import struct
import uuid
from array import array
from pathlib import Path
from urllib.parse import quote

from scripts.intelligence_snapshot import digest, safe_root
from scripts.intelligence_transfer import read_json
from scripts.qualify_qdrant_restore import call, wait_ready

TABLES = {
    "catalog": ("media_assets", "media_analysis", "native_assets", "media_selections"),
    "embeddings": ("media_embeddings", "retrieval_records"),
    "captions": ("semantic_observations", "prepared_caption_lineage", "prepared_caption_summary_lineage", "transcripts"),
    "temporal": ("media_nodes", "semantic_observations", "asset_contexts", "temporal_depth_jobs"),
}


def open_db(root):
    root = safe_root(root)
    manifest = read_json(root / "manifest.json")
    entries = [e for e in manifest["files"] if e["role"] == "sqlite"]
    if len(entries) != 1:
        raise ValueError("One frozen catalog database is required")
    path = safe_root(root / entries[0]["path"])
    if root not in path.parents or digest(path) != entries[0]["sha256"]:
        raise ValueError("Catalog checksum mismatch")
    return sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)


def table_digest(db, table):
    h, count = hashlib.sha256(), 0
    for row in db.execute(f'SELECT * FROM "{table}" ORDER BY rowid'):
        for value in row:
            if value is None:
                data = b"n"
            elif isinstance(value, bytes):
                data = b"b" + value
            elif isinstance(value, float):
                data = b"f" + struct.pack("!d", value)
            elif isinstance(value, int):
                data = b"i" + str(value).encode()
            else:
                data = b"s" + value.encode("utf-8")
            h.update(len(data).to_bytes(8, "big"))
            h.update(data)
        count += 1
    return count, h.digest()


def vector_equal(blob, vector):
    source = array("f")
    source.frombytes(blob)
    if len(source) != len(vector):
        return False
    norm = math.sqrt(sum(x * x for x in source))
    scale = norm if norm else 1.0
    return all(abs(x / scale - y) <= 3e-5 for x, y in zip(source, vector))


def reconcile(source_root, restored_root):
    with open_db(source_root) as source, open_db(restored_root) as restored:
        groups = {}
        for group, tables in TABLES.items():
            count = 0
            for table in tables:
                left, right = table_digest(source, table), table_digest(restored, table)
                if left != right:
                    raise ValueError("Restored table differs from frozen export")
                count += left[0]
            groups[group] = {"tables": len(tables), "rows": count, "matched": True}

        expected = {}
        for identity, space in restored.execute("SELECT id,space FROM retrieval_records WHERE vector IS NOT NULL"):
            collection = "companion_" + hashlib.sha256(space.encode()).hexdigest()[:24]
            expected.setdefault(collection, set()).add(str(uuid.uuid5(uuid.NAMESPACE_URL, identity)))
        expected_total = sum(len(ids) for ids in expected.values())
        matched = mismatch = unreferenced = 0
        collections = call("GET", "/collections")["result"]["collections"]
        for item in collections:
            name = item["name"]
            ids = expected.get(name)
            offset = None
            while True:
                body = {"limit": 128, "with_payload": True, "with_vector": ids is not None}
                if offset is not None:
                    body["offset"] = offset
                page = call("POST", f"/collections/{quote(name, safe='')}/points/scroll", body)["result"]
                points = page["points"]
                if ids is None:
                    unreferenced += len(points)
                else:
                    identities = [p.get("payload", {}).get("id") for p in points]
                    valid = [i for i in identities if isinstance(i, str)]
                    rows = {}
                    if valid:
                        placeholders = ",".join("?" for _ in valid)
                        rows = {r[0]: r for r in restored.execute(
                            "SELECT id,asset_id,revision,level,provider,vector FROM retrieval_records WHERE id IN (" + placeholders + ")", valid)}
                    for point in points:
                        payload = point.get("payload") or {}
                        identity = payload.get("id")
                        row = rows.get(identity)
                        point_id = str(point["id"])
                        if (point_id not in ids or row is None or str(uuid.uuid5(uuid.NAMESPACE_URL, identity)) != point_id
                                or any(payload.get(k) != row[i] for i, k in enumerate(("id", "asset_id", "revision", "level", "provider")))
                                or not isinstance(point.get("vector"), list) or not vector_equal(row[5], point["vector"])):
                            mismatch += 1
                            continue
                        ids.remove(point_id)
                        matched += 1
                offset = page["next_page_offset"]
                if offset is None:
                    break
        missing = sum(len(ids) for ids in expected.values())
        return {"tables": groups, "source_vector_spaces": len(expected), "source_vectors": expected_total,
                "matched_vectors": matched, "missing_vectors": missing, "mismatched_vectors": mismatch,
                "unreferenced_points": unreferenced, "active_vectors_verified": missing == 0 and mismatch == 0,
                "unreferenced_points_preserved": True}


def inspect_unreferenced(restored_root):
    """Classify points in collections absent from the frozen retrieval catalog."""
    with open_db(restored_root) as db:
        known = {"companion_" + hashlib.sha256(row[0].encode()).hexdigest()[:24]
                 for row in db.execute("SELECT DISTINCT space FROM retrieval_records WHERE vector IS NOT NULL")}
        counts = {"collections": 0, "points": 0, "retrieval_records": 0,
                  "media_embeddings": 0, "vocabulary_embeddings": 0, "missing_payload_ids": 0}
        for item in call("GET", "/collections")["result"]["collections"]:
            if item["name"] in known:
                continue
            counts["collections"] += 1
            name, offset = quote(item["name"], safe=""), None
            while True:
                body = {"limit": 128, "with_payload": True, "with_vector": False}
                if offset is not None:
                    body["offset"] = offset
                page = call("POST", f"/collections/{name}/points/scroll", body)["result"]
                for point in page["points"]:
                    counts["points"] += 1
                    identity = (point.get("payload") or {}).get("id")
                    if not isinstance(identity, str):
                        counts["missing_payload_ids"] += 1
                        continue
                    for table in ("retrieval_records", "media_embeddings", "vocabulary_embeddings"):
                        if db.execute(f'SELECT 1 FROM "{table}" WHERE id=? LIMIT 1', (identity,)).fetchone():
                            counts[table] += 1
                offset = page["next_page_offset"]
                if offset is None:
                    break
        return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--restore", required=True)
    parser.add_argument("--confirm-isolated", action="store_true", required=True)
    parser.add_argument("--unreferenced-only", action="store_true")
    args = parser.parse_args()
    try:
        wait_ready()
        result = inspect_unreferenced(args.restore) if args.unreferenced_only else reconcile(args.source, args.restore)
        print(json.dumps(result))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        raise SystemExit("Isolated reconciliation failed. Inspect protected local evidence.")
