"""Standalone Mac-side client for the private frozen-export intake.

No private paths, tokens or content digests are printed. Run enrollment before
send. The public CA fingerprint and enrollment key fingerprint are verified
through the existing trusted coordination channel.
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import ssl
import sqlite3
import subprocess
import tempfile
import urllib.request
import urllib.error
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def origin_url(value):
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.path not in ("", "/") or parsed.username or parsed.query or parsed.fragment:
        raise ValueError("HTTPS origin required")
    return value.rstrip("/")


def request(url, context, data=None, headers=None, method=None, limit=16384):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                         urllib.request.HTTPSHandler(context=context))
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with opener.open(req, timeout=120) as response:
        body = response.read(limit + 1)
        if len(body) > limit:
            raise ValueError("Response too large")
        return body


def private_file(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)


def enroll(action, origin, pin, directory):
    origin = origin_url(origin)
    if not re.fullmatch(r"[0-9a-f]{64}", pin):
        raise ValueError("CA fingerprint required")
    # Only the public CA is fetched without validation, then pinned before use.
    ca = request(origin + "/ca.pem", ssl._create_unverified_context())
    match = re.fullmatch(rb"\s*-----BEGIN CERTIFICATE-----\s+([A-Za-z0-9+/=\s]+)-----END CERTIFICATE-----\s*", ca)
    if not match or not hmac.compare_digest(hashlib.sha256(base64.b64decode(b"".join(match[1].split()), validate=True)).hexdigest(), pin):
        raise ValueError("CA identity mismatch")
    state = Path(directory).expanduser()
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if state.is_symlink() or state.stat().st_mode & 0o077:
        raise ValueError("Private state directory required")
    ca_path = state / "ca.pem"
    if not ca_path.exists():
        private_file(ca_path, ca)
    elif ca_path.read_bytes() != ca:
        raise ValueError("CA mismatch")
    context = ssl.create_default_context(cafile=str(ca_path))
    key = state / "enrollment-key.pem"
    if action == "request":
        if not key.exists():
            private_file(key, b"")
            subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072", "-out", str(key)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        pem = subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout"], capture_output=True, check=True).stdout
        der = base64.b64decode(b"".join(pem.splitlines()[1:-1]), validate=True)
        fp = hashlib.sha256(der).hexdigest()
        reply = json.loads(request(origin + "/public-key", context, pem))
        if reply["fingerprint"] != fp:
            raise ValueError("Public key mismatch")
        return {"public_key_sha256": fp}
    pem = subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout"], capture_output=True, check=True).stdout
    fp = hashlib.sha256(base64.b64decode(b"".join(pem.splitlines()[1:-1]), validate=True)).hexdigest()
    encrypted = request(origin + "/bundle/" + fp, context)
    plain = subprocess.run(["openssl", "pkeyutl", "-decrypt", "-inkey", str(key), "-pkeyopt", "rsa_padding_mode:oaep",
                            "-pkeyopt", "rsa_oaep_md:sha256", "-pkeyopt", "rsa_mgf1_md:sha256"],
                           input=encrypted, capture_output=True, check=True).stdout
    bundle = json.loads(plain)
    token = bundle["backup_write_token"]
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise ValueError("Invalid scoped credential")
    private_file(state / "backup-token", token.encode("ascii"))
    key.unlink()
    return {"credential_installed": True}


def file_hash(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def discover_frozen():
    """Find one explicitly declared export in bounded BlackBox-owned locations."""
    bases = [Path.home() / ".local/share", Path.home() / "Library/Application Support",
             Path.home() / "Library/Caches", Path(tempfile.gettempdir())]
    matches, seen = [], set()
    for base in bases:
        try:
            children = list(base.iterdir())
        except OSError:
            continue
        for child in children:
            if (not child.name.lower().startswith(("blackbox", "intelligence", "media-store"))
                    or child.is_symlink() or not child.is_dir()):
                continue
            for parent, dirs, files in os.walk(child, followlinks=False):
                p = Path(parent)
                if len(p.relative_to(child).parts) > 4:
                    dirs[:] = []
                    continue
                dirs[:] = [d for d in dirs if not (p / d).is_symlink() and d not in {"node_modules", ".git", ".venv"}]
                if "manifest.json" not in files:
                    continue
                manifest_path = p / "manifest.json"
                if manifest_path in seen:
                    continue
                seen.add(manifest_path)
                try:
                    if manifest_path.is_symlink() or manifest_path.stat().st_size > 4 * 1024**2:
                        continue
                    m = json.loads(manifest_path.read_text(encoding="utf-8"))
                    roles = {e.get("role") for e in m.get("files", [])}
                    if (m.get("schema") == 1 and m.get("consistency_method") == "coordinated-frozen-export"
                            and {"sqlite", "vector", "evidence", "manifest"} <= roles
                            and sum(e.get("bytes", 0) for e in m["files"]) > 1024**2):
                        matches.append(p)
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
    if len(matches) != 1:
        raise ValueError("A unique coordinated frozen export is required")
    return matches[0]


def send(root, origin, directory):
    origin = origin_url(origin)
    state = Path(directory).expanduser()
    root = Path(root).expanduser().resolve()
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema") != 1 or manifest.get("consistency_method") != "coordinated-frozen-export" or not manifest.get("generation"):
        raise ValueError("Coordinated frozen export required")
    entries = manifest["files"]
    if not 1 <= len(entries) <= 10000 or not {"sqlite", "vector", "evidence", "manifest"} <= {e["role"] for e in entries}:
        raise ValueError("Incomplete inventory")
    if sum(e["bytes"] for e in entries) + (root / "manifest.json").stat().st_size > 50 * 1024**3:
        raise ValueError("Export exceeds approved intake ceiling")
    token = (state / "backup-token").read_text(encoding="ascii")
    context = ssl.create_default_context(cafile=str(state / "ca.pem"))
    headers = {"Authorization": "Bearer " + token}
    files = []
    for entry in entries:
        rel = PurePosixPath(entry["path"])
        if rel.is_absolute() or ".." in rel.parts or "\\" in entry["path"] or str(rel) != entry["path"]:
            raise ValueError("Invalid inventory path")
        path = root.joinpath(*rel.parts)
        if path.is_symlink() or root not in path.resolve().parents or path.stat().st_size != entry["bytes"] or file_hash(path) != entry["sha256"]:
            raise ValueError("Export changed")
        if entry["role"] == "sqlite":
            with sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True) as db:
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Frozen SQLite integrity failed")
        files.append(path)
    files.append(root / "manifest.json")
    for path in files:
        sha = file_hash(path)
        try:
            request(origin + "/v1/blobs/" + sha, context, headers=headers, method="HEAD", limit=0)
            continue
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
        with path.open("rb") as stream:
            request(origin + "/v1/blobs/" + sha, context, stream,
                    {**headers, "Content-Length": str(path.stat().st_size)}, "PUT", limit=0)
    request(origin + "/v1/seal", context, file_hash(files[-1]).encode("ascii"), headers, "POST", limit=0)
    return {"sealed": True, "files": len(entries)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("request", "receive", "send"))
    parser.add_argument("--origin", required=True)
    parser.add_argument("--directory", required=True)
    parser.add_argument("--ca-sha256")
    parser.add_argument("--root")
    parser.add_argument("--discover-frozen", action="store_true")
    args = parser.parse_args()
    if args.action == "send":
        if bool(args.root) == args.discover_frozen:
            parser.error("Provide exactly one of --root or --discover-frozen")
        result = send(discover_frozen() if args.discover_frozen else args.root, args.origin, args.directory)
    else:
        result = enroll(args.action, args.origin, args.ca_sha256 or "", args.directory)
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        raise SystemExit("Private intelligence transfer failed. Inspect protected local evidence.")
