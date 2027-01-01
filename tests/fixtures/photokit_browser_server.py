"""Isolated synthetic gateway for the optional PhotoKit browser qualification."""
import datetime
import hashlib
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def main():
    root = Path(sys.argv[1]).resolve()
    video = root / "synthetic.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "color=c=blue:s=320x240:r=24", "-t", "2", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(video)], check=True)
    data = video.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    local = root / "projects" / "Local" / "ingest" / "originals"
    local.mkdir(parents=True)
    shutil.copyfile(video, local / "local.mp4")
    (root / "upstream").write_text("synthetic-upstream")
    (root / "access").write_text(hashlib.sha256(b"synthetic-explorer").hexdigest())
    os.environ.update({
        "MEDIA_SYNC_PROJECTS_ROOT": str(root / "projects"),
        "MEDIA_SYNC_TEMP_ROOT": str(root / "temp"),
        "MEDIA_SYNC_AUTO_REINDEX": "0",
        "MEDIA_SYNC_PHOTOKIT_ORIGIN": "https://synthetic.invalid",
        "MEDIA_SYNC_PHOTOKIT_STORE_ID": "synthetic_store_identity",
        "MEDIA_SYNC_PHOTOKIT_TOKEN_FILE": str(root / "upstream"),
        "MEDIA_SYNC_PHOTOKIT_ACCESS_HASH_FILE": str(root / "access"),
    })
    os.environ.pop("MEDIA_SYNC_PHOTOKIT_CA_FILE", None)
    from app.sources.photokit import PhotoKitAdapter

    items = [{"asset_id": f"{i:032x}", "revision": f"rev-{i}", "source": "apple_photos",
              "title": f"Synthetic {i}", "duration_seconds": 2.0, "artwork_available": False,
              "representation": {"kind": "canonical", "profile": "standard",
                                 "encoder": "native-640x480-v1", "digest": digest,
                                 "size": len(data), "store_id": "synthetic_store_identity"}}
             for i in range(18, 0, -1)]

    def upstream(request):
        if request.headers.get("authorization") != "Bearer synthetic-upstream":
            return httpx.Response(401)
        path = request.url.path
        if path == "/api/media/durable/publications":
            start = int(request.url.params.get("cursor", 0))
            limit = int(request.url.params["limit"])
            return httpx.Response(200, json={"items": items[start:start + limit],
                "next_cursor": str(start + limit) if start + limit < len(items) else None})
        match = re.fullmatch(r"/api/media/durable/publications/([0-9a-f]{32})", path)
        if match:
            item = next((i for i in items if i["asset_id"] == match[1]
                         and i["revision"] == request.url.params.get("revision")), None)
            return httpx.Response(200, json=item) if item else httpx.Response(404)
        if re.fullmatch(r"/api/media/durable/[0-9a-f]{32}/video", path):
            body, status = data, 200
            headers = {"ETag": '"' + digest + '"', "Content-Length": str(len(body))}
            if "range" in request.headers:
                start, end = map(int, request.headers["range"][6:].split("-"))
                body, status = body[start:end + 1], 206
                headers.update({"Content-Length": str(len(body)),
                                "Content-Range": f"bytes {start}-{end}/{len(data)}"})
            return httpx.Response(status, headers=headers,
                                  stream=httpx.ByteStream(b"" if request.method == "HEAD" else body))
        return httpx.Response(404)

    PhotoKitAdapter.client = lambda self: httpx.Client(
        base_url="https://synthetic.invalid", transport=httpx.MockTransport(upstream),
        headers={"Authorization": "Bearer synthetic-upstream"})
    from app.main import app

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False).sign(key, hashes.SHA256()))
    (root / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (root / "key.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    (root / "port").write_text(str(sock.getsockname()[1]))
    uvicorn.Server(uvicorn.Config(app, ssl_certfile=str(root / "cert.pem"), ssl_keyfile=str(root / "key.pem"),
                                 access_log=False, log_level="warning")).run(sockets=[sock])


if __name__ == "__main__":
    main()
