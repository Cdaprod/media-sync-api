"""Verify frozen collection snapshots against a fresh isolated Qdrant instance.

Run only in a helper container sharing the network namespace of a new Qdrant
container with no published ports. The fixed loopback endpoint must be empty.
The private inventory is never printed. No collections are deleted.
"""
import argparse
import hashlib
import http.client
import json
import os
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from scripts.intelligence_snapshot import digest, safe_root
from scripts.intelligence_transfer import read_json


def call(method, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", 6333, timeout=900)
    try:
        data = json.dumps(body).encode() if body is not None else None
        conn.request(method, path, body=data, headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Qdrant operation failed")
        return json.loads(response.read())
    finally:
        conn.close()


def upload(name, path, sha):
    boundary = uuid.uuid4().hex
    first = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"snapshot\"; "
             'filename="snapshot.bin"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
    last = f"\r\n--{boundary}--\r\n".encode()
    conn = http.client.HTTPConnection("127.0.0.1", 6333, timeout=900)
    try:
        conn.putrequest("POST", f"/collections/{quote(name)}/snapshots/upload?priority=snapshot&checksum={sha}")
        conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
        conn.putheader("Content-Length", str(len(first) + path.stat().st_size + len(last)))
        conn.endheaders()
        conn.send(first)
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                conn.send(block)
        conn.send(last)
        response = conn.getresponse()
        if response.status != 200 or json.loads(response.read()).get("result") is not True:
            raise ValueError("Snapshot recovery failed")
    finally:
        conn.close()


def ids_digest(ids):
    encoded = sorted(json.dumps(i, sort_keys=True, separators=(",", ":"), ensure_ascii=True) for i in ids)
    return hashlib.sha256("".join(i + "\n" for i in encoded).encode()).hexdigest()


def qualify(root, inventory):
    root = safe_root(root)
    manifest = read_json(inventory)
    entries = manifest.get("collections")
    if manifest.get("schema") != 1 or not isinstance(entries, list) or not 1 <= len(entries) <= 100:
        raise ValueError("Invalid private inventory")
    if call("GET", "/collections")["result"]["collections"]:
        raise ValueError("An empty isolated instance is required")
    checked = []
    for entry in entries:
        rel = PurePosixPath(entry["snapshot"])
        if rel.is_absolute() or ".." in rel.parts or "\\" in str(rel) or not rel.parts:
            raise ValueError("Invalid snapshot path")
        path = safe_root(root.joinpath(*rel.parts))
        if root not in path.parents or not path.is_file() or digest(path) != entry["sha256"]:
            raise ValueError("Snapshot integrity mismatch")
        if type(entry.get("points")) is not int or entry["points"] < 0 or len(entry.get("ids_sha256", "")) != 64:
            raise ValueError("Source point inventory required")
        checked.append((path, entry))
    total, probes = 0, 0
    for index, (path, entry) in enumerate(checked):
        name = f"restore_{index:04d}"
        upload(name, path, entry["sha256"])
        count = call("POST", f"/collections/{name}/points/count", {"exact": True})["result"]["count"]
        ids, offset, sample = set(), None, None
        while True:
            body = {"limit": 512, "with_payload": False, "with_vector": False}
            if offset is not None:
                body["offset"] = offset
            result = call("POST", f"/collections/{name}/points/scroll", body)["result"]
            ids.update(p["id"] for p in result["points"])
            if sample is None and result["points"]:
                sample = result["points"][0]["id"]
            offset = result["next_page_offset"]
            if offset is None:
                break
            if len(ids) > entry["points"]:
                raise ValueError("Unexpected restored points")
        if count != entry["points"] or len(ids) != count or ids_digest(ids) != entry["ids_sha256"]:
            raise ValueError("Restored point inventory mismatch")
        if sample is not None:
            point = call("POST", f"/collections/{name}/points", {"ids": [sample], "with_vector": True})["result"][0]
            vector = point["vector"]
            using = None
            if isinstance(vector, dict):
                using, vector = next(((k, v) for k, v in vector.items() if isinstance(v, list) and v and isinstance(v[0], (int, float))), (None, None))
            if isinstance(vector, list) and vector and isinstance(vector[0], (int, float)):
                query = {"query": vector, "limit": 3, "with_payload": False}
                if using is not None:
                    query["using"] = using
                hits = call("POST", f"/collections/{name}/points/query", query)["result"]["points"]
                if not hits or any(p["id"] not in ids for p in hits):
                    raise ValueError("Native search probe failed")
                probes += 1
        total += count
    return {"verified": True, "collections": len(checked), "points": total, "native_search_probes": probes}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--inventory", required=True)
    parser.add_argument("--confirm-isolated-empty", action="store_true", required=True)
    args = parser.parse_args()
    print(json.dumps(qualify(args.root, args.inventory)))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        raise SystemExit("Isolated vector restoration failed. Inspect protected local evidence.")
