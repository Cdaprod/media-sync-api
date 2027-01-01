"""Exercise native recovery only in a new, empty, network-isolated Qdrant."""
import argparse
import http.client
import json
import tempfile
from pathlib import Path
from urllib.parse import quote

from scripts.intelligence_snapshot import digest
from scripts.qualify_qdrant_restore import call, ids_digest, qualify


def run():
    if call("GET", "/collections")["result"]["collections"]:
        raise ValueError("An empty isolated instance is required")
    name = "synthetic_fixture"
    call("PUT", f"/collections/{name}", {"vectors": {"size": 3, "distance": "Cosine"}})
    call("PUT", f"/collections/{name}/points?wait=true", {"points": [
        {"id": 1, "vector": [1.0, 0.0, 0.0]}, {"id": 2, "vector": [0.0, 1.0, 0.0]},
        {"id": 3, "vector": [0.0, 0.0, 1.0]}]})
    snapshot = call("POST", f"/collections/{name}/snapshots")["result"]["name"]
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        conn = http.client.HTTPConnection("127.0.0.1", 6333, timeout=120)
        try:
            conn.request("GET", f"/collections/{name}/snapshots/{quote(snapshot)}")
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError("Synthetic snapshot download failed")
            with (root / "fixture.snapshot").open("wb") as out:
                for block in iter(lambda: response.read(1024 * 1024), b""):
                    out.write(block)
        finally:
            conn.close()
        # Only the synthetic collection created above is removed in this isolated instance.
        call("DELETE", f"/collections/{name}")
        inventory = {"schema": 1, "collections": [{"snapshot": "fixture.snapshot",
            "sha256": digest(root / "fixture.snapshot"), "points": 3, "ids_sha256": ids_digest([1, 2, 3])}]}
        (root / "inventory.json").write_text(json.dumps(inventory))
        return {**qualify(root, root / "inventory.json"), "synthetic_only": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--confirm-isolated-empty", action="store_true", required=True)
    parser.parse_args()
    try:
        print(json.dumps(run()))
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        raise SystemExit("Synthetic native recovery failed. Inspect isolated test state.")
