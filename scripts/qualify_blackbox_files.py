"""Read-only, in-process qualification. Run in an isolated container with a RO mount."""
import argparse
import collections
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.api import blackbox_files as files


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--require-mount", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        token = Path(temp) / "hash"
        token.write_text(hashlib.sha256(b"isolated-test").hexdigest())
        os.environ["BLACKBOX_FILES_CREDENTIAL_FILE"] = str(token)
        store = files.FilesInventory(args.root, "isolated_desktop_source", require_mount=args.require_mount)
        files._inventory = store
        started = time.monotonic()
        store.scan()
        if store.records is None:
            raise RuntimeError("Source unavailable")
        # A changed indexed file needs a second unchanged observation.
        time.sleep(31)
        store.scan()
        app = FastAPI()
        app.include_router(files.router)
        counts = collections.Counter()
        with TestClient(app, base_url="https://isolated") as client:
            auth = {"Authorization": "Bearer isolated-test"}
            assert client.get("/api/blackbox-files/v1/assets").status_code == 401
            offset = 0
            while offset is not None:
                response = client.get("/api/blackbox-files/v1/assets", params={"offset": offset}, headers=auth)
                response.raise_for_status()
                page = response.json()
                offset = page["next_offset"]
                for item in page["assets"]:
                    counts["discovered"] += 1
                    counts["intelligence_eligible"] += 1
                    counts["artwork_available"] += item["artwork_available"]
                    counts["codec_" + item["codec"]] += 1
                    url = f"/api/blackbox-files/v1/assets/{item['asset_id']}/content?revision={item['revision']}"
                    head = client.head(url, headers=auth)
                    part = client.get(url, headers={**auth, "Range": "bytes=0-63"})
                    with store.records[item["asset_id"]][0].open("rb") as stream:
                        expected = stream.read(64)
                    if head.status_code == 200 and part.status_code == 206 and part.content == expected:
                        counts["range_verified"] += 1
                    else:
                        counts["range_failed"] += 1
        print(json.dumps({"scope": "isolated read-only source API", "counts": counts,
                          "seconds": round(time.monotonic()-started, 2), "production_activated": False}, sort_keys=True))


if __name__ == "__main__":
    main()
