"""Measure the commissioned origin with the fixed synthetic commissioning object.

Credentials come from the process environment and are never included in output.
Measurements from the desktop host do not establish MacBook LAN performance.
"""
import concurrent.futures
import hashlib
import http.client
import json
import math
import os
import ssl
import time
import urllib.parse
from pathlib import Path


def main():
    origin = urllib.parse.urlsplit(os.environ["BLACKBOX_DESKTOP_ORIGIN"])
    if origin.scheme != "https" or not origin.hostname or origin.path not in ("", "/"):
        raise SystemExit("Invalid origin configuration")
    reader = os.environ["BLACKBOX_DESKTOP_READ_TOKEN"]
    identity = os.environ["BLACKBOX_DESKTOP_STORE_ID"]
    context = ssl.create_default_context(cafile=os.environ.get("BLACKBOX_DESKTOP_CA_FILE"))
    payload = hashlib.shake_256(b"MEDIA-STORE-01 commissioned synthetic probe").digest(65536)
    digest = hashlib.sha256(payload).hexdigest()
    path = "/api/blackbox/v1/objects/" + digest

    def connection():
        return http.client.HTTPSConnection(origin.hostname, origin.port or 443,
                                           context=context, timeout=20)

    def check_protocol():
        writer = os.environ["BLACKBOX_DESKTOP_WRITE_TOKEN"]
        def request(method, route, token=None, extra=None):
            conn = connection()
            headers = dict(extra or {})
            if token:
                headers["Authorization"] = "Bearer " + token
            try:
                conn.request(method, route, headers=headers)
                response = conn.getresponse()
                return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
            finally:
                conn.close()
        base = "/api/blackbox/v1"
        if request("GET", base + "/capacity")[0] != 401:
            raise ValueError("Anonymous access accepted")
        if request("GET", base + "/capacity", writer)[0] != 401:
            raise ValueError("Write token accepted for read")
        if request("GET", base + "/uploads/" + digest, reader)[0] != 401:
            raise ValueError("Read token accepted for write")
        status, headers, body = request("HEAD", path, reader)
        if status != 200 or headers.get("content-length") != str(len(payload)) or body:
            raise ValueError("HEAD failed")
        status, headers, _ = request("GET", path, reader, {"Range": "bytes=999999-"})
        if status != 416 or headers.get("content-range") != f"bytes */{len(payload)}":
            raise ValueError("Unsatisfiable range failed")
        status, _, body = request("GET", path, reader, {"Range": "bytes=0-99", "If-Range": '"other"'})
        if status != 200 or body != payload:
            raise ValueError("If-Range mismatch failed")
        status, _, prefix = request("GET", path, reader, {"Range": "bytes=0-999"})
        status2, _, tail = request("GET", path, reader, {"Range": f"bytes=1000-{len(payload)-1}"})
        if status != 206 or status2 != 206 or prefix + tail != payload:
            raise ValueError("Resume verification failed")

    def sample(conn, index, connect):
        handshake = None
        if connect:
            started = time.perf_counter()
            conn.connect()
            handshake = (time.perf_counter() - started) * 1000
        start = (index * 997) % (len(payload) - 4096)
        end = start + 4095
        started = time.perf_counter()
        conn.request("GET", path, headers={"Authorization": "Bearer " + reader,
            "Range": f"bytes={start}-{end}", "If-Range": '"' + digest + '"'})
        response = conn.getresponse()
        first = response.read(1)
        first_ms = (time.perf_counter() - started) * 1000
        body = first + response.read()
        if (response.status != 206 or body != payload[start:end + 1]
                or response.getheader("X-BlackBox-Store-ID") != identity
                or response.getheader("Content-Range") != f"bytes {start}-{end}/{len(payload)}"):
            raise ValueError("Range verification failed")
        return handshake, first_ms, (time.perf_counter() - started) * 1000

    def summary(values):
        values = sorted(values)
        def percentile(p):
            return round(values[max(0, math.ceil(len(values) * p) - 1)], 3)
        return {"n": len(values), "p50_ms": percentile(.50),
                "p95_ms": percentile(.95), "p99_ms": percentile(.99)}

    check_protocol()
    cold = []
    for i in range(50):
        conn = connection()
        try:
            cold.append(sample(conn, i, True))
        finally:
            conn.close()
    conn = connection()
    try:
        conn.connect()
        warm = [sample(conn, i, False) for i in range(50)]
    finally:
        conn.close()

    def concurrent_sample(i):
        conn = connection()
        try:
            return sample(conn, i, True)
        finally:
            conn.close()
    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        parallel = list(pool.map(concurrent_sample, range(50)))
    elapsed = time.perf_counter() - started

    disk = []
    root = os.environ.get("BLACKBOX_BENCHMARK_HOST_ROOT")
    if root:
        file = Path(root) / "objects" / (digest + ".mp4")
        for i in range(50):
            start = (i * 997) % (len(payload) - 4096)
            started = time.perf_counter()
            with file.open("rb") as stream:
                stream.seek(start)
                data = stream.read(4096)
            disk.append((time.perf_counter() - started) * 1000)
            if data != payload[start:start + 4096]:
                raise ValueError("Disk range verification failed")
    print(json.dumps({
        "evidence": "synthetic, desktop host to private LAN address; not MacBook or presented frames",
        "cache": "OS and service cache not flushed",
        "range_bytes": 4096, "cold_connection_tls": summary([x[0] for x in cold]),
        "cold_connection_range_first_byte": summary([x[1] for x in cold]),
        "warm_connection_range_first_byte": summary([x[1] for x in warm]),
        "warm_connection_range_complete": summary([x[2] for x in warm]),
        "four_reader_range_first_byte": summary([x[1] for x in parallel]),
        "four_reader_payload_mib_per_s": round(50 * 4096 / elapsed / 1024**2, 3),
        "host_disk_range": summary(disk) if disk else None,
        "all_ranges_verified": True, "scoped_auth_head_416_if_range_resume_verified": True}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        raise SystemExit("Commissioning benchmark failed; inspect protected configuration.")
