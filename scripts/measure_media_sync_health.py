"""Read-only health latency probe for an explicitly supplied authorized host."""
import argparse
import http.client
import json
import math
from pathlib import Path
import socket
import ssl
import time

def summary(values):
    ordered = sorted(values)
    return {"n": len(ordered), **{f"p{int(p*100)}": round(ordered[math.ceil(p*len(ordered))-1], 3)
                                  for p in (.50, .95, .99)}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--connect-host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--tls-name")
    parser.add_argument("--ca")
    parser.add_argument("--samples", type=int, default=30)
    args = parser.parse_args()
    if not 1 <= args.samples <= 1000 or (args.ca and not args.tls_name):
        parser.error("Invalid sample count or TLS configuration")
    context = ssl.create_default_context() if args.tls_name else None
    if args.ca:
        certificate = Path(args.ca).read_bytes()
        if certificate.startswith((b"\xff\xfe", b"\xfe\xff")):
            context.load_verify_locations(cadata=certificate.decode("utf-16"))
        else:
            context.load_verify_locations(cafile=args.ca)
    connect, tls, first = [], [], []
    for _ in range(args.samples):
        start = time.perf_counter()
        sock = socket.create_connection((args.connect_host, args.port), timeout=10)
        connect.append((time.perf_counter() - start) * 1000)
        try:
            if context:
                start = time.perf_counter()
                sock = context.wrap_socket(sock, server_hostname=args.tls_name)
                tls.append((time.perf_counter() - start) * 1000)
            start = time.perf_counter()
            sock.sendall(b"GET /health HTTP/1.1\r\nHost: " +
                         (args.tls_name or args.connect_host).encode("ascii") +
                         b"\r\nConnection: close\r\n\r\n")
            response = http.client.HTTPResponse(sock)
            response.begin()
            if response.status != 200 or not response.read(1):
                raise RuntimeError("Health response failed")
            first.append((time.perf_counter() - start) * 1000)
            response.read()
        finally:
            sock.close()
    print(json.dumps({"connect_ms": summary(connect), "tls_ms": summary(tls) if tls else None,
                      "request_first_body_byte_ms": summary(first)}, indent=2))


if __name__ == "__main__":
    main()
