"""Synthetic-only Linux/Docker qualification. Requires an empty, dedicated bind mount."""
import argparse
import concurrent.futures
import hashlib
import http.client
import json
import math
import os
import resource
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from app.api.blackbox_objects import _is_mountpoint, _writer_lock

MIB = 1024**2


def summary(values):
    ordered = sorted(values)
    def percentile(p):
        return round(ordered[max(0, math.ceil(p * len(ordered)) - 1)], 3)
    return {"n": len(ordered), "p50": percentile(.50), "p95": percentile(.95),
            "p99": percentile(.99)}


def timed(fn):
    start = time.perf_counter()
    result = fn()
    return result, (time.perf_counter() - start) * 1000


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--synthetic-only", action="store_true", required=True)
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if not _is_mountpoint(root) or any(root.iterdir()):
        raise SystemExit("An empty, dedicated mount point is required")
    identity = "synthetic-" + secrets.token_hex(16)
    (root / ".blackbox-storage-id").write_text(identity, encoding="utf-8")
    reader, writer = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    sha = lambda value: hashlib.sha256(value).hexdigest()
    env = dict(os.environ, BLACKBOX_OBJECT_ROOT=str(root), BLACKBOX_OBJECT_STORE_ID=identity,
               BLACKBOX_OBJECT_READ_SHA256=sha(reader.encode()),
               BLACKBOX_OBJECT_WRITE_SHA256=sha(writer.encode()),
               BLACKBOX_OBJECT_MAX_BYTES=str(1024 * MIB), BLACKBOX_OBJECT_RESERVE_BYTES="0",
               MEDIA_SYNC_PROJECTS_ROOT="/nonexistent-public-test-root")
    env.pop("BLACKBOX_OBJECT_CREDENTIAL_FILE", None)
    payload = hashlib.shake_256(b"media-store-01 synthetic fixture").digest(16 * MIB)
    digest = sha(payload)
    base = "/api/blackbox/v1"
    read = {"Authorization": "Bearer " + reader}
    write = {"Authorization": "Bearer " + writer}
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = listener.getsockname()[1]
    process = None
    with tempfile.TemporaryDirectory() as temp:
        cert, key = str(Path(temp) / "cert.pem"), str(Path(temp) / "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", key, "-out", cert, "-days", "1", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        context = ssl.create_default_context(cafile=cert)

        def start():
            return subprocess.Popen([sys.executable, "-m", "uvicorn", "app.private_blackbox:app",
                "--fd", str(listener.fileno()), "--ssl-certfile", cert, "--ssl-keyfile", key,
                "--no-proxy-headers", "--no-access-log", "--log-level", "warning"],
                env=env, pass_fds=(listener.fileno(),), stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)

        def connection():
            return http.client.HTTPSConnection("localhost", port, context=context, timeout=30)

        def request(method, path, headers=None, body=None, conn=None):
            own = conn is None
            conn = conn or connection()
            try:
                conn.request(method, path, body=body, headers=headers or {})
                response = conn.getresponse()
                first = response.read(1)
                data = first + response.read()
                return response.status, dict(response.getheaders()), data
            finally:
                if own:
                    conn.close()

        def ready():
            for _ in range(100):
                try:
                    status, _, _ = request("GET", base + "/capacity", read)
                    if status == 200:
                        return
                except (OSError, http.client.HTTPException):
                    pass
                if process.poll() is not None:
                    break
                time.sleep(.1)
            raise RuntimeError("Isolated TLS service did not become ready")

        def upload(offset, chunk):
            status, _, body = request("PUT", base + "/uploads/" + digest,
                dict(write, **{"Upload-Offset": str(offset), "Upload-Length": str(len(payload))}), chunk)
            assert status == 200
            return json.loads(body)

        try:
            process = start()
            ready()
            connect_ms, tls_ms = [], []
            for _ in range(30):
                sock, ms = timed(lambda: socket.create_connection(("127.0.0.1", port), timeout=10))
                connect_ms.append(ms)
                secure, ms = timed(lambda: context.wrap_socket(sock, server_hostname="localhost"))
                tls_ms.append(ms)
                secure.close()
            for ctx, hostname in ((ssl.create_default_context(), "localhost"), (context, "wrong.invalid")):
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
                        ctx.wrap_socket(sock, server_hostname=hostname)
                except ssl.SSLCertVerificationError:
                    continue
                raise AssertionError("Invalid TLS identity accepted")
            assert request("GET", base + "/capacity", write)[0] == 401
            with _writer_lock(root):
                status, headers, _ = request("PUT", base + "/uploads/" + digest,
                    dict(write, **{"Upload-Offset": "0", "Upload-Length": str(len(payload))}), payload[:1])
                assert status == 409
            _, upload_first_ms = timed(lambda: upload(0, payload[:4*MIB]))
            process.terminate()
            process.wait(timeout=10)
            process = start()
            ready()
            status, _, body = request("GET", base + "/uploads/" + digest, write)
            assert status == 200 and json.loads(body)["offset"] == 4*MIB
            _, resume_ms = timed(lambda: [upload(i, payload[i:i+4*MIB])
                                          for i in range(4*MIB, len(payload), 4*MIB)])
            assert upload(0, payload[:4*MIB])["complete"]
            url = base + "/objects/" + digest
            cold, cold_ms = timed(lambda: request("GET", url, dict(read, Range="bytes=0-262143")))
            assert cold[0] == 206 and cold[2] == payload[:262144]
            assert request("HEAD", url, read)[0] == 200
            assert request("GET", url, dict(read, Range="bytes=999999999-"))[0] == 416
            assert request("GET", url, dict(read, Range="bytes=0-1", **{"If-Range": '"old"'}))[0] == 200
            for _ in range(20):
                interrupted = connection()
                interrupted.request("GET", url, headers=read)
                response = interrupted.getresponse()
                etag = response.getheader("ETag")
                first = response.read(65536)
                response.close()
                interrupted.close()
                status, _, rest = request("GET", url, dict(read,
                    Range=f"bytes={len(first)}-", **{"If-Range": etag}))
                assert status == 206 and first + rest == payload
            ranges, ttfb = [], []
            conn = connection()
            try:
                for i in range(80):
                    offset = ((i * 104729) % (len(payload) - 262144))
                    def sample():
                        started = time.perf_counter()
                        conn.request("GET", url, headers=dict(read, Range=f"bytes={offset}-{offset+262143}"))
                        response = conn.getresponse()
                        first = response.read(1)
                        ms = (time.perf_counter() - started) * 1000
                        body = first + response.read()
                        assert response.status == 206 and body == payload[offset:offset+262144]
                        return ms
                    first_ms, elapsed = timed(sample)
                    ranges.append(elapsed)
                    ttfb.append(first_ms)
            finally:
                conn.close()
            def parallel(i):
                offset = (i * 104729) % (len(payload) - 262144)
                status, _, data = request("GET", url, dict(read, Range=f"bytes={offset}-{offset+262143}"))
                assert status == 206 and data == payload[offset:offset+262144]
            def concurrent_run():
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    list(pool.map(parallel, range(64)))
            _, parallel_ms = timed(concurrent_run)
            sequential = []
            for _ in range(3):
                result, ms = timed(lambda: request("GET", url, read))
                assert result[0] == 200 and sha(result[2]) == digest
                sequential.append(ms)
            usage = resource.getrusage(resource.RUSAGE_CHILDREN)
            server_status = Path(f"/proc/{process.pid}/status").read_text()
            rss = next(line for line in server_status.splitlines() if line.startswith("VmRSS:"))
            stat_fields = Path(f"/proc/{process.pid}/stat").read_text().rsplit(")", 1)[1].split()
            server_cpu = (int(stat_fields[11]) + int(stat_fields[12])) / os.sysconf("SC_CLK_TCK")
            allocated = sum(getattr(p.stat(), "st_blocks", 0) * 512
                            for p in root.rglob("*") if p.is_file())
            report = {
                "evidence": "synthetic, isolated Docker TLS loopback and host bind; no remote client",
                "conditions": {"payload_bytes": len(payload), "range_bytes": 262144,
                               "parallel_readers": 8, "tls": "validated localhost test CA"},
                "connect_ms": summary(connect_ms), "tls_handshake_ms": summary(tls_ms),
                "cold_first_range_ms": round(cold_ms, 3), "warm_range_ms": summary(ranges),
                "warm_first_body_byte_read_ms": summary(ttfb),
                "sequential_ms": summary(sequential),
                "sequential_mib_s": round(3 * len(payload) / MIB / (sum(sequential)/1000), 3),
                "parallel_64_ranges_ms": round(parallel_ms, 3),
                "parallel_mib_s": round(64 * 262144 / MIB / (parallel_ms/1000), 3),
                "initial_chunk_ms": round(upload_first_ms, 3), "resume_remaining_ms": round(resume_ms, 3),
                "upload_mib_s": round(12 / (resume_ms/1000), 3),
                "restart_resume": True, "invalid_tls_rejected": True, "scopes_verified": True,
                "cross_process_writer_lock": True,
                "interrupted_read_resume": True,
                "allocated_bytes_estimate": allocated, "storage_amplification_estimate": round(allocated/len(payload), 4),
                "range_payload_transfer_amplification": 1.0, "server_rss": rss.split(":", 1)[1].strip(),
                "current_server_cpu_seconds": round(server_cpu, 3),
                "prior_server_cpu_seconds": round(usage.ru_utime + usage.ru_stime, 3),
                "client_cpu_seconds": round(resource.getrusage(resource.RUSAGE_SELF).ru_utime +
                                            resource.getrusage(resource.RUSAGE_SELF).ru_stime, 3)}
            print(json.dumps(report, indent=2))
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            listener.close()


if __name__ == "__main__":
    main()
