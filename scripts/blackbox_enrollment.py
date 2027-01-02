"""Short-lived, pinned TLS enrollment for the private BlackBox origin.

The server accepts public keys and serves only the public CA or explicitly
approved RSA-encrypted bundles. Approval requires an independently verified
public-key fingerprint. No token is sent to this server in plaintext.
"""
import argparse
import base64
import hashlib
import hmac
import http.server
import ipaddress
import json
import os
import re
import shutil
import ssl
import subprocess
import threading
import urllib.request
from pathlib import Path


def fingerprint(pem, kind):
    match = re.fullmatch(r"\s*-----BEGIN " + kind + r"-----\s+([A-Za-z0-9+/=\s]+)-----END "
                         + kind + r"-----\s*", pem.decode("ascii"))
    if not match:
        raise ValueError("Invalid PEM")
    der = base64.b64decode("".join(match.group(1).split()), validate=True)
    return hashlib.sha256(der).hexdigest()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(origin, path, context, data=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                         urllib.request.HTTPSHandler(context=context))
    req = urllib.request.Request(origin + path, data=data)
    with opener.open(req, timeout=15) as response:
        result = response.read(16385)
        if len(result) > 16384:
            raise ValueError("Response too large")
        return result


def serve(args):
    address = ipaddress.ip_address(args.bind)
    if not address.is_private or address.is_unspecified or address.is_loopback:
        raise ValueError("Private interface required")
    root = Path(args.directory).resolve()
    requests = root / "requests"
    bundles = root / "bundles"
    requests.mkdir(exist_ok=True)
    bundles.mkdir(exist_ok=True)
    ca = Path(args.ca).read_bytes()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, body, content_type="application/octet-stream"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/ca.pem":
                return self.respond(200, ca, "application/x-pem-file")
            match = re.fullmatch(r"/bundle/([0-9a-f]{64})", self.path)
            if match:
                file = bundles / (match[1] + ".bin")
                if file.is_file() and file.stat().st_size <= 1024:
                    return self.respond(200, file.read_bytes())
            self.respond(404, b"")

        def do_POST(self):
            if self.path != "/public-key" or self.headers.get("Transfer-Encoding"):
                return self.respond(404, b"")
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096:
                    return self.respond(400, b"")
                pem = self.rfile.read(size)
                if len(pem) != size:
                    return self.respond(400, b"")
                fp = fingerprint(pem, "PUBLIC KEY")
                file = requests / (fp + ".pem")
                if not file.exists() and len(list(requests.iterdir())) >= 8:
                    return self.respond(429, b"")
                try:
                    with file.open("xb") as out:
                        out.write(pem)
                except FileExistsError:
                    pass
                return self.respond(200, json.dumps({"fingerprint": fp}).encode(), "application/json")
            except (OSError, ValueError, UnicodeError):
                return self.respond(400, b"")

    server = http.server.ThreadingHTTPServer((args.bind, args.port), Handler)
    server.daemon_threads = True
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(args.cert, args.key)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    timer = threading.Timer(args.seconds, server.shutdown)
    timer.daemon = True
    timer.start()
    try:
        server.serve_forever()
    finally:
        timer.cancel()
        server.server_close()


def client(args):
    origin = args.origin.rstrip("/")
    from urllib.parse import urlsplit
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username:
        raise ValueError("HTTPS origin required")
    if not re.fullmatch(r"[0-9a-f]{64}", args.ca_sha256):
        raise ValueError("CA fingerprint required")
    # Bootstrap only the public CA. Its independently supplied fingerprint is
    # checked before it is trusted for any subsequent request.
    ca = fetch(origin, "/ca.pem", ssl._create_unverified_context())
    if not hmac.compare_digest(fingerprint(ca, "CERTIFICATE"), args.ca_sha256):
        raise ValueError("CA fingerprint mismatch")
    state = Path(args.directory).expanduser()
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt" and state.stat().st_mode & 0o077:
        raise ValueError("Private directory permissions required")
    ca_file = state / "ca.pem"
    ca_file.write_bytes(ca)
    context = ssl.create_default_context(cafile=str(ca_file))
    key = state / "enrollment-key.pem"
    openssl = shutil.which("openssl")
    if not openssl:
        raise ValueError("OpenSSL is required")
    if args.action == "request":
        if not key.exists():
            fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out:
                subprocess.run([openssl, "genpkey", "-algorithm", "RSA", "-pkeyopt",
                                "rsa_keygen_bits:3072"], stdout=out, stderr=subprocess.DEVNULL,
                               check=True)
        pem = subprocess.run([openssl, "pkey", "-in", str(key), "-pubout"],
                             capture_output=True, check=True).stdout
        fp = fingerprint(pem, "PUBLIC KEY")
        reply = json.loads(fetch(origin, "/public-key", context, pem))
        if not hmac.compare_digest(fp, reply["fingerprint"]):
            raise ValueError("Public key fingerprint mismatch")
        print(json.dumps({"public_key_sha256": fp}))
    else:
        pem = subprocess.run([openssl, "pkey", "-in", str(key), "-pubout"],
                             capture_output=True, check=True).stdout
        fp = fingerprint(pem, "PUBLIC KEY")
        encrypted = fetch(origin, "/bundle/" + fp, context)
        decrypted = subprocess.run([openssl, "pkeyutl", "-decrypt", "-inkey", str(key),
                                    "-pkeyopt", "rsa_padding_mode:oaep",
                                    "-pkeyopt", "rsa_oaep_md:sha256",
                                    "-pkeyopt", "rsa_mgf1_md:sha256"],
                                   input=encrypted, capture_output=True, check=True).stdout
        bundle = json.loads(decrypted)
        if set(bundle) != {"store_id", "read_token", "write_token"} or bundle["read_token"] == bundle["write_token"]:
            raise ValueError("Invalid credential bundle")
        target = state / "credentials.json"
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(decrypted)
        key.unlink()
        print(json.dumps({"credentials_installed": True}))


def main():
    parser = argparse.ArgumentParser()
    subs = parser.add_subparsers(dest="action", required=True)
    server = subs.add_parser("serve")
    for name in ("bind", "directory", "ca", "cert", "key"):
        server.add_argument("--" + name, required=True)
    server.add_argument("--port", type=int, default=9444)
    server.add_argument("--seconds", type=int, default=3600)
    for action in ("request", "receive"):
        sub = subs.add_parser(action)
        for name in ("origin", "ca-sha256", "directory"):
            sub.add_argument("--" + name, required=True)
    args = parser.parse_args()
    if args.action == "serve":
        if not 60 <= args.seconds <= 7200:
            raise ValueError("Invalid enrollment lifetime")
        serve(args)
    else:
        client(args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        raise SystemExit("Enrollment failed. Check pinned identity and protected configuration.")
