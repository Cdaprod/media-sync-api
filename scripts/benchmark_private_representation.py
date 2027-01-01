"""Bounded, read-only range benchmark for one BlackBox-approved representation.

Run on the authorized gateway with its existing private configuration. The
manifest stays local and no object identifiers or credentials are printed.
"""
import argparse
import concurrent.futures
import hashlib
import hmac
import http.client
import json
import math
import os
import random
import re
import ssl
import time
import urllib.parse
from pathlib import Path


def benchmark(manifest, budget):
    meta = json.loads(Path(manifest).read_text(encoding="utf-8"))
    digest, size = meta["digest"], meta["size"]
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or type(size) is not int or size <= 0:
        raise ValueError("Invalid representation manifest")
    if not 1024**2 <= budget <= 64 * 1024**2:
        raise ValueError("Invalid transfer budget")
    origin = urllib.parse.urlsplit(os.environ["BLACKBOX_DESKTOP_ORIGIN"])
    if (origin.scheme != "https" or not origin.hostname or origin.username or origin.password
            or origin.query or origin.fragment or origin.path not in ("", "/")):
        raise ValueError("Invalid private origin")
    ca = Path(os.environ["BLACKBOX_DESKTOP_CA_FILE"]).read_text(encoding="ascii").strip()
    pin = os.environ["BLACKBOX_DESKTOP_CA_SHA256"]
    if not re.fullmatch(r"[0-9a-f]{64}", pin) or not hmac.compare_digest(
            hashlib.sha256(ssl.PEM_cert_to_DER_cert(ca)).hexdigest(), pin):
        raise ValueError("Private CA identity mismatch")
    context = ssl.create_default_context(cadata=ca)
    token = os.environ["BLACKBOX_DESKTOP_READ_TOKEN"]
    identity = os.environ["BLACKBOX_DESKTOP_STORE_ID"]
    small = min(size, 64 * 1024)
    large = min(size, 512 * 1024)
    rng = random.Random(1)
    offsets = [rng.randrange(size - small + 1) for _ in range(20)]
    plans = {
        "new_connection": [(offset, small) for offset in offsets],
        "reused_connection": [(offset, small) for offset in offsets],
        "sequential": [((i % (size // large)) * large, large) for i in range(4)],
        "four_readers": [(offset, small) for offset in offsets[:8]],
    }
    # Reduce observations to fit the explicit byte budget before any request.
    while sum(n for plan in plans.values() for _, n in plan) > budget:
        key = max(plans, key=lambda k: sum(n for _, n in plans[k]))
        if len(plans[key]) <= 1:
            raise ValueError("Budget is too small for all cases")
        plans[key].pop()

    def connection():
        return http.client.HTTPSConnection(origin.hostname, origin.port or 443, context=context, timeout=20)

    def sample(conn, item):
        offset, length = item
        started = time.perf_counter()
        conn.request("GET", "/api/blackbox/v1/objects/" + digest, headers={
            "Authorization": "Bearer " + token, "Range": f"bytes={offset}-{offset+length-1}",
            "If-Range": '"' + digest + '"'})
        response = conn.getresponse()
        if (response.status != 206 or response.getheader("Content-Length") != str(length)
                or response.getheader("Content-Range") != f"bytes {offset}-{offset+length-1}/{size}"
                or response.getheader("ETag") != '"' + digest + '"'
                or response.getheader("X-BlackBox-Store-ID") != identity):
            raise ValueError("Invalid range response")
        first = response.read(1)
        first_ms = (time.perf_counter() - started) * 1000
        data = first + response.read(length)
        if len(data) != length:
            raise ValueError("Incomplete range")
        return first_ms, (time.perf_counter() - started) * 1000, len(data)

    def fresh(item):
        conn = connection()
        try:
            return sample(conn, item)
        finally:
            conn.close()

    def stats(values):
        values = sorted(values)
        def p(q):
            return round(values[max(0, math.ceil(len(values) * q) - 1)], 3)
        return {"n": len(values), "p50_ms": p(.5), "p95_ms": p(.95), "p99_ms": p(.99)}

    result = {}
    total = 0
    for name, items in plans.items():
        started = time.perf_counter()
        if name == "new_connection":
            samples = [fresh(item) for item in items]
        elif name == "four_readers":
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                samples = list(pool.map(fresh, items))
        else:
            conn = connection()
            try:
                conn.connect()
                samples = [sample(conn, item) for item in items]
            finally:
                conn.close()
        elapsed = time.perf_counter() - started
        transferred = sum(s[2] for s in samples)
        total += transferred
        result[name] = {"first_byte": stats([s[0] for s in samples]),
                        "complete": stats([s[1] for s in samples]),
                        "payload_mib_per_s": round(transferred / elapsed / 1024**2, 3)}
    return {"evidence": "authenticated range transport only", "os_cache_flushed": False,
            "payload_bytes": total, "requested_bytes": total, "payload_amplification": 1.0,
            "wire_amplification_measured": False,
            "cases": result, "presented_frames_measured": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True, help="Private BlackBox representation manifest")
    parser.add_argument("--byte-budget", type=int, default=8 * 1024**2)
    args = parser.parse_args()
    try:
        print(json.dumps(benchmark(args.manifest, args.byte_budget), indent=2))
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        raise SystemExit("Range benchmark failed. Inspect protected local configuration.")
