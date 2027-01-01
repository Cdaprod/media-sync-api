"""Private, write-only HTTPS intake for frozen intelligence exports.

The server accepts hash-addressed blobs into a fresh protected staging directory.
It never serves files or opens the authoritative databases. Materialization is a
separate local operation. All deployment values come from protected configuration.
"""
import argparse
import hashlib
import hmac
import http.server
import json
import os
import re
import shutil
import ssl
import subprocess
import threading
import time
import urllib.request
import uuid
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from scripts.intelligence_snapshot import digest, inspect, safe_root

HASH = re.compile(r"[0-9a-f]{64}")
CHUNK = 1024 * 1024


def read_json(path, limit=4 * CHUNK):
    with Path(path).open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Metadata too large")
    return json.loads(data)


def validate_manifest(manifest):
    if (manifest.get("schema") != 1 or not isinstance(manifest.get("generation"), str)
            or not manifest["generation"] or manifest.get("consistency_method") != "coordinated-frozen-export"):
        raise ValueError("Coordinated export required")
    entries = manifest.get("files")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 10000:
        raise ValueError("Invalid inventory")
    seen, roles = set(), set()
    for entry in entries:
        name = entry["path"]
        rel = PurePosixPath(name)
        parts = rel.parts
        if (not parts or rel.is_absolute() or str(rel) != name or "\\" in name or ":" in name
                or any(p in (".", "..") or p.endswith((".", " ")) or PureWindowsPath(p).is_reserved()
                       or any(c in p for c in '<>"|?*\x00') for p in parts)
                or name.casefold() in seen or name.casefold() in {"manifest.json", "complete.json"}
                or name.endswith(("-wal", "-shm", "-journal"))
                or entry.get("role") not in {"sqlite", "vector", "evidence", "manifest", "other"}
                or type(entry.get("bytes")) is not int or entry["bytes"] < 0
                or not isinstance(entry.get("sha256"), str) or not HASH.fullmatch(entry["sha256"])):
            raise ValueError("Invalid inventory entry")
        seen.add(name.casefold())
        roles.add(entry["role"])
    if not {"sqlite", "vector", "evidence", "manifest"} <= roles:
        raise ValueError("Incomplete inventory")
    return entries


def used_bytes(root):
    return sum(p.stat().st_size for p in root.iterdir() if p.is_file())


def guard(config):
    # The protected host script verifies the physical volume, marker and exclusions.
    subprocess.run(config["guard_argv"], check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=30)
    root = safe_root(config["staging"])
    if not root.is_dir():
        raise ValueError("Protected staging directory required")
    return root


def serve(config, allow_loopback=False):
    import ipaddress
    address = ipaddress.ip_address(config["bind"])
    if not address.is_private or address.is_unspecified or (address.is_loopback and not allow_loopback):
        raise ValueError("Private interface required")
    if not HASH.fullmatch(config["token_sha256"]) or config["max_bytes"] <= 0 or config["reserve_bytes"] < 0:
        raise ValueError("Invalid intake policy")
    guard(config)
    lifetime = config["expires_unix"] - time.time()
    if not 0 < lifetime <= 7200:
        raise ValueError("Intake lifetime must be at most two hours")

    class Handler(http.server.BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(60)
            super().setup()

        def log_message(self, *args):
            pass

        def reply(self, status):
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def authorized(self):
            auth = self.headers.get_all("Authorization", [])
            return len(auth) == 1 and auth[0].startswith("Bearer ") and hmac.compare_digest(
                hashlib.sha256(auth[0][7:].encode()).hexdigest(), config["token_sha256"])

        def do_HEAD(self):
            if not self.authorized():
                return self.reply(401)
            match = re.fullmatch(r"/v1/blobs/([0-9a-f]{64})", self.path)
            if not match:
                return self.reply(404)
            try:
                path = safe_root(guard(config) / match[1])
                if not path.is_file():
                    return self.reply(404)
                return self.reply(200 if digest(path) == match[1] else 409)
            except (OSError, ValueError, subprocess.SubprocessError):
                return self.reply(503)

        def do_POST(self):
            if not self.authorized():
                return self.reply(401)
            if self.path != "/v1/seal" or self.headers.get("Transfer-Encoding") or self.headers.get_all("Content-Length") != ["64"]:
                return self.reply(400)
            try:
                sha = self.rfile.read(64).decode("ascii")
                if not HASH.fullmatch(sha):
                    return self.reply(400)
                root = guard(config)
                path = safe_root(root / sha)
                if digest(path) != sha:
                    return self.reply(422)
                entries = validate_manifest(read_json(path))
                for entry in entries:
                    blob = safe_root(root / entry["sha256"])
                    if not blob.is_file() or blob.stat().st_size != entry["bytes"] or digest(blob) != entry["sha256"]:
                        return self.reply(422)
                seal = safe_root(config["seal_path"])
                if seal.exists():
                    return self.reply(200 if seal.read_text(encoding="ascii") == sha else 409)
                with seal.open("x", encoding="ascii") as out:
                    out.write(sha)
                    out.flush()
                    os.fsync(out.fileno())
                threading.Timer(0.2, self.server.shutdown).start()
                return self.reply(201)
            except (OSError, ValueError, KeyError, UnicodeError, subprocess.SubprocessError):
                return self.reply(503)

        def do_PUT(self):
            match = re.fullmatch(r"/v1/blobs/([0-9a-f]{64})", self.path)
            if not self.authorized():
                return self.reply(401)
            lengths = self.headers.get_all("Content-Length", [])
            if not match or self.headers.get("Transfer-Encoding") or len(lengths) != 1:
                return self.reply(400)
            try:
                length = int(lengths[0])
                if length < 0:
                    raise ValueError()
                root = guard(config)
                if safe_root(config["seal_path"]).exists():
                    return self.reply(409)
                target = root / match[1]
                if target.exists():
                    if safe_root(target).is_file() and target.stat().st_size == length and digest(target) == match[1]:
                        return self.reply(200)
                    return self.reply(409)
                if (used_bytes(root) + length > config["max_bytes"]
                        or shutil.disk_usage(root).free - length < config["reserve_bytes"]):
                    return self.reply(507)
                temp = root / (uuid.uuid4().hex + ".part")
                try:
                    h = hashlib.sha256()
                    with temp.open("xb") as out:
                        remaining = length
                        while remaining:
                            block = self.rfile.read(min(CHUNK, remaining))
                            if not block:
                                raise ValueError("Incomplete upload")
                            out.write(block)
                            h.update(block)
                            remaining -= len(block)
                        out.flush()
                        os.fsync(out.fileno())
                    if h.hexdigest() != match[1]:
                        return self.reply(422)
                    # Single-threaded server and a protected, fresh staging directory.
                    os.link(temp, target)
                    return self.reply(201)
                finally:
                    if temp.exists():
                        temp.unlink()
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                return self.reply(503)

    class PrivateServer(http.server.HTTPServer):
        def handle_error(self, request, client_address):
            # Do not emit request paths, identifiers or credential material.
            pass

    server = PrivateServer((str(address), config.get("port", 9445)), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(config["cert"], config["key"])
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    timer = threading.Timer(lifetime, server.shutdown)
    timer.daemon = True
    timer.start()
    try:
        server.serve_forever()
    finally:
        timer.cancel()
        server.server_close()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def send(root, origin, ca, token_file):
    root = safe_root(root)
    manifest, _ = inspect(root)
    entries = validate_manifest(manifest)
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.path not in ("", "/") or parsed.username or parsed.query or parsed.fragment:
        raise ValueError("HTTPS origin required")
    context = ssl.create_default_context(cafile=ca)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                         urllib.request.HTTPSHandler(context=context))
    token = Path(token_file).read_text(encoding="utf-8").strip()
    for path in [root.joinpath(*PurePosixPath(e["path"]).parts) for e in entries] + [root / "manifest.json"]:
        sha = digest(path)
        with path.open("rb") as stream:
            req = urllib.request.Request(origin.rstrip("/") + "/v1/blobs/" + sha, data=stream, method="PUT",
                                         headers={"Authorization": "Bearer " + token, "Content-Length": str(path.stat().st_size)})
            with opener.open(req, timeout=120) as response:
                if response.status not in (200, 201):
                    raise ValueError("Upload failed")
    return {"uploaded": True, "files": len(entries), "manifest_sha256": digest(root / "manifest.json")}


def materialize(config, manifest_sha, destination):
    if not HASH.fullmatch(manifest_sha):
        raise ValueError("Invalid manifest digest")
    root = guard(config)
    manifest_path = safe_root(root / manifest_sha)
    if digest(manifest_path) != manifest_sha:
        raise ValueError("Manifest mismatch")
    manifest = read_json(manifest_path)
    entries = validate_manifest(manifest)
    total = sum(e["bytes"] for e in entries)
    if total > config["max_bytes"] or shutil.disk_usage(root).free - total < config["reserve_bytes"]:
        raise ValueError("Insufficient capacity")
    destination = safe_root(destination)
    if root.parent not in destination.parents or destination == root or root in destination.parents:
        raise ValueError("Destination must be separate within backup namespace")
    for entry in entries:
        source = safe_root(root / entry["sha256"])
        if source.stat().st_size != entry["bytes"] or digest(source) != entry["sha256"]:
            raise ValueError("Blob mismatch")
    destination.mkdir(mode=0o700, exist_ok=False)
    for entry in entries:
        target = destination.joinpath(*PurePosixPath(entry["path"]).parts)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (root / entry["sha256"]).open("rb") as src, target.open("xb") as out:
            shutil.copyfileobj(src, out, CHUNK)
            out.flush()
            os.fsync(out.fileno())
    with (destination / "manifest.json").open("xb") as out:
        out.write(manifest_path.read_bytes())
        out.flush()
        os.fsync(out.fileno())
    inspect(destination)
    return {"verified": True, "files": len(entries), "bytes": total}


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    for action, names in (("serve", ("config",)), ("send", ("root", "origin", "ca", "token-file")),
                          ("materialize", ("config", "manifest-sha", "destination"))):
        p = sub.add_parser(action)
        for name in names:
            p.add_argument("--" + name, required=True)
    args = parser.parse_args()
    if args.action == "serve":
        serve(read_json(args.config))
        return
    if args.action == "send":
        result = send(args.root, args.origin, args.ca, args.token_file)
    else:
        result = materialize(read_json(args.config), args.manifest_sha, args.destination)
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        raise SystemExit("Intelligence transfer failed. Inspect protected local evidence.")
