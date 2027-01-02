"""Synthetic cross-image rollback check on a dedicated Linux bind mount."""
import argparse
import hashlib
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from app.api.blackbox_objects import _is_mountpoint


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--mode", choices=("publish", "verify"), required=True)
    parser.add_argument("--synthetic-only", action="store_true", required=True)
    parser.add_argument("--probe-client", action="store_true")
    parser.add_argument("--qualify-rotation", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if not _is_mountpoint(root):
        raise SystemExit("Dedicated mount point required")
    marker = root / ".blackbox-storage-id"
    if args.mode == "publish":
        if any(root.iterdir()):
            raise SystemExit("An empty test mount is required")
        marker.write_text("synthetic-rollback-" + secrets.token_hex(16))
    if marker.is_symlink() or not marker.is_file():
        raise SystemExit("Synthetic marker required")
    identity = marker.read_text().strip()
    if not re.fullmatch(r"synthetic-rollback-[0-9a-f]{32}", identity):
        raise SystemExit("Synthetic marker required")
    payload = hashlib.shake_256(b"MEDIA-STORE-01 rollback fixture").digest(5 * 1024**2)
    digest = hashlib.sha256(payload).hexdigest()
    reader, writer = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    token_hash = lambda token: hashlib.sha256(token.encode()).hexdigest()
    env = dict(os.environ, BLACKBOX_OBJECT_ROOT=str(root), BLACKBOX_OBJECT_STORE_ID=identity,
               BLACKBOX_OBJECT_READ_SHA256=token_hash(reader), BLACKBOX_OBJECT_WRITE_SHA256=token_hash(writer),
               BLACKBOX_OBJECT_MAX_BYTES=str(1024**3), BLACKBOX_OBJECT_RESERVE_BYTES="0",
               MEDIA_SYNC_PROJECTS_ROOT="/nonexistent-public-test-root")
    env.pop("BLACKBOX_OBJECT_CREDENTIAL_FILE", None)
    with tempfile.TemporaryDirectory() as temp, socket.socket() as listener:
        cert, key = str(Path(temp) / "cert.pem"), str(Path(temp) / "key.pem")
        policy = Path(temp) / "policy.json"
        def set_policy(read_tokens, write_tokens):
            pending = Path(temp) / "policy.next"
            pending.write_text(json.dumps({"read": [token_hash(t) for t in read_tokens],
                                           "write": [token_hash(t) for t in write_tokens]}))
            os.replace(pending, policy)
        if args.qualify_rotation:
            set_policy([reader], [writer])
            env["BLACKBOX_OBJECT_CREDENTIAL_FILE"] = str(policy)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", key, "-out", cert, "-days", "1", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        context = ssl.create_default_context(cafile=cert)
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        process = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.private_blackbox:app",
            "--fd", str(listener.fileno()), "--ssl-certfile", cert, "--ssl-keyfile", key,
            "--no-proxy-headers", "--no-access-log", "--log-level", "warning"],
            env=env, pass_fds=(listener.fileno(),), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def request(method, path, token, body=None, extra=None):
            conn = http.client.HTTPSConnection("localhost", port, context=context, timeout=30)
            try:
                conn.request(method, "/api/blackbox/v1" + path, body=body,
                             headers={"Authorization": "Bearer " + token, **(extra or {})})
                response = conn.getresponse()
                return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
            finally:
                conn.close()
        try:
            for _ in range(100):
                try:
                    if request("GET", "/capacity", reader)[0] == 200:
                        break
                except (OSError, http.client.HTTPException):
                    pass
                if process.poll() is not None:
                    raise RuntimeError("Private origin failed to start")
                time.sleep(.1)
            else:
                raise RuntimeError("Private origin did not become ready")
            if args.probe_client:
                from scripts.verify_blackbox_origin import verify
                probe = verify(f"https://localhost:{port}", identity, reader, writer, cert, publish=True)
                assert probe["range_verified"]
            if args.mode == "publish":
                for offset in range(0, len(payload), 4 * 1024**2):
                    part = payload[offset:offset + 4 * 1024**2]
                    status, _, body = request("PUT", "/uploads/" + digest, writer, part,
                        {"Upload-Offset": str(offset), "Upload-Length": str(len(payload))})
                    assert status == 200 and json.loads(body)["offset"] == offset + len(part)
            status, headers, body = request("GET", "/objects/" + digest, reader,
                extra={"Range": "bytes=123-456", "If-Range": '"' + digest + '"'})
            assert status == 206 and body == payload[123:457]
            assert headers["x-blackbox-store-id"] == identity
            status, _, body = request("GET", "/objects/" + digest, reader)
            assert status == 200 and hashlib.sha256(body).hexdigest() == digest
            if args.qualify_rotation:
                next_reader, next_writer = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                set_policy([reader, next_reader], [writer, next_writer])
                assert request("GET", "/capacity", next_reader)[0] == 200
                assert request("GET", "/uploads/" + digest, next_writer)[0] == 200
                set_policy([next_reader], [next_writer])
                assert request("GET", "/capacity", reader)[0] == 401
                assert request("GET", "/uploads/" + digest, writer)[0] == 401
                assert request("GET", "/capacity", next_reader)[0] == 200
                assert request("GET", "/uploads/" + digest, next_writer)[0] == 200
            print(json.dumps({"mode": args.mode, "verified": True, "bytes": len(payload),
                              "range_verified": True, "rotation_verified": args.qualify_rotation}))
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    main()
