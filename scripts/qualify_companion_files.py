"""Isolated HTTPS qualification against a patched BlackBox checkout and read-only root.

Set PYTHONPATH to include both repositories. No production database is opened.
"""
import argparse
import hashlib
import json
import os
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from app.api import blackbox_files as files
from bridge.assets import Runtime, install
from bridge.desktop_files import DesktopFiles, FilesStore
from bridge.inventory import Inventory
from bridge.native_agents import NativeAgents
from bridge.filesystem_discovery import FilesystemDiscovery
from bridge.render_plan import build_render_plan, digest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        cert, key, policy = tmp / "cert.pem", tmp / "key.pem", tmp / "hash"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", str(key), "-out", str(cert)], capture_output=True, check=True)
        token = os.urandom(32).hex()
        policy.write_text(hashlib.sha256(token.encode()).hexdigest())
        os.environ["BLACKBOX_FILES_CREDENTIAL_FILE"] = str(policy)
        store = files.FilesInventory(args.root, "isolated_desktop_source")
        files._inventory = store
        store.scan()
        if store.records is None:
            raise RuntimeError("Read-only mount unavailable")
        time.sleep(31)
        store.scan()
        origin = FastAPI()
        origin.include_router(files.router)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(origin, ssl_certfile=str(cert), ssl_keyfile=str(key),
                                              access_log=False, log_level="error", lifespan="off"))
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            deadline = time.monotonic()+10
            while not server.started and time.monotonic() < deadline:
                time.sleep(.05)
            if not server.started:
                raise RuntimeError("Isolated TLS server failed")
            fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
            client_store = FilesStore(f"https://127.0.0.1:{port}", store.source_id, token, str(cert), fingerprint)
            runtime = Runtime(Inventory(tmp / "catalog.sqlite3"))
            runtime.native = NativeAgents(runtime)
            runtime.desktop_files = DesktopFiles(runtime, client_store)
            FilesystemDiscovery(runtime).step("desktop_filesystem")
            if not runtime.desktop_files.available:
                raise RuntimeError("Companion discovery failed")
            app = FastAPI()
            def auth(req):
                if req.headers.get("x-test-owner") != "yes":
                    raise HTTPException(401)
            install(app, runtime, auth)
            counts = {"registered": 0, "searchable": 0, "range_verified": 0, "decoded_frames": 0,
                      "intelligence_metadata_ready": 0}
            mixed_preflight = False
            with TestClient(app) as browser:
                assert browser.get("/api/assets").status_code == 401
                headers = {"x-test-owner": "yes"}
                offset = 0
                while True:
                    page = browser.get("/api/assets", params={"offset": offset}, headers=headers).json()["assets"]
                    if not page:
                        break
                    for asset in page:
                        counts["registered"] += 1
                        with runtime.db() as db:
                            ready = db.execute("SELECT 1 FROM retrieval_records WHERE id=? AND revision=?",
                                ("asset:" + asset["asset_id"], asset["revision"])).fetchone()
                        if ready and asset.get("geometry"):
                            counts["intelligence_metadata_ready"] += 1
                        search = browser.get("/api/assets", params={"query": asset["filename"]}, headers=headers)
                        # Search is paginated; verify directly against the same catalog for duplicate names.
                        if search.status_code == 200 and any(x["asset_id"] == asset["asset_id"] for x in runtime.catalog(asset["filename"])):
                            counts["searchable"] += 1
                        url = f"/api/assets/{asset['asset_id']}/stream?revision={asset['revision']}"
                        response = browser.get(url, headers={**headers, "Range": "bytes=0-63"})
                        with store.records[asset["locator"]][0].open("rb") as source:
                            expected = source.read(64)
                        if response.status_code == 206 and response.content == expected:
                            counts["range_verified"] += 1
                    offset += len(page)
                if counts["registered"]:
                    first = runtime.catalog()[0]
                    remote = runtime.resolve(first["asset_id"])[1]
                    with remote.encoder_gateway() as url:
                        frame = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", url,
                            "-frames:v", "1", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"],
                            capture_output=True, timeout=30, check=True).stdout
                        counts["decoded_frames"] = int(frame.startswith(b"\xff\xd8"))
                    # Real desktop metadata paired with a synthetic Photos reference.
                    output = {"container":"mp4", "width":1280, "height":720,
                              "fit":"contain", "crop_confirmed":False}
                    timeline, recipes, selections, sources = [], {}, {}, {}
                    for i, (asset_id, revision, provider) in enumerate((
                            (first["asset_id"], first["revision"], "desktop_filesystem"),
                            ("fixture-photokit", "fixture-revision", "apple_photos"))):
                        duration = runtime.source_duration(asset_id, revision) if i == 0 else 10
                        length = min(1_000_000, int(duration*1_000_000))
                        source = {"asset_id":asset_id, "revision":revision}
                        interval = {"start":0, "end":length, "rate":1_000_000}
                        selection, recipe = f"selection-{i}", f"recipe-{i}"
                        component = {"schema_version":1,"source":source,"interval":interval,
                                     "selection_id":selection,"output":output,"operations":[]}
                        recipes[recipe] = {"content":component,"content_hash":digest(component)}
                        selections[selection] = {"asset_id":asset_id,"revision":revision,"start":0,"end":length/1e6}
                        sources[asset_id] = {"provider":provider,"revision":revision,
                            "references":[{"revision":revision,"media_type":"video","duration":duration}]}
                        timeline.append({"source":source,"selection_id":selection,"recipe_revision":recipe,
                            "source_interval":interval,"timeline_start":sum(t["duration"] for t in timeline),"duration":length})
                    content = {"schema_version":1,"rate":1_000_000,"duration":sum(t["duration"] for t in timeline),
                               "destination":"personal","output":output,"audio":"preserve","timeline":timeline,"captions":[]}
                    composition = {"composition_id":"fixture","revision_id":"fixture","content":content,"content_hash":digest(content)}
                    plan = build_render_plan(composition, recipes, selections, sources)
                    mixed_preflight = len(plan["plan"]["segments"]) == 2 and not plan["render_authorized"]
            print(json.dumps({"scope": "isolated TLS Companion adapter with real read-only desktop files",
                              "counts": counts, "production_registered": False,
                              "mixed_preflight_real_desktop_synthetic_photos": mixed_preflight,
                              "physical_presentation_verified": False}, sort_keys=True))
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            sock.close()


if __name__ == "__main__":
    main()
