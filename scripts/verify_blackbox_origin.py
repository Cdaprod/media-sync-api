"""Validate a commissioned TLS origin. Synthetic publication is explicitly opt-in."""
import argparse
import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import ssl
import time


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def verify(origin, identity, reader, writer=None, ca=None, publish=False):
    url = urllib.parse.urlsplit(origin)
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.path not in ("", "/") or url.query or url.fragment or not identity or not reader):
        raise ValueError("Invalid origin configuration")
    if publish and (not writer or writer == reader):
        raise ValueError("Distinct write credential required")
    context = ssl.create_default_context(cafile=ca)
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                         urllib.request.HTTPSHandler(context=context))
    base = origin.rstrip("/") + "/api/blackbox/v1"

    def request(path, token, method="GET", data=None, headers=None, limit=8192):
        req = urllib.request.Request(base + path, method=method, data=data, headers=headers or {})
        req.add_unredirected_header("Authorization", "Bearer " + token)
        with client.open(req, timeout=20) as response:
            body = response.read(limit + 1)
            if len(body) > limit:
                raise ValueError("Response exceeded expected bound")
            return response.status, response.headers, body

    def document(path, token, **kwargs):
        status, _, body = request(path, token, **kwargs)
        value = json.loads(body)
        if status != 200 or value.get("store_id") != identity:
            raise ValueError("Service identity mismatch")
        return value

    capacity = document("/capacity", reader)
    if not all(type(capacity.get(k)) is int for k in ("used_bytes", "available_bytes", "ceiling_bytes")):
        raise ValueError("Invalid capacity response")
    result = {"tls_identity_verified": True, "store_identity_verified": True,
              "capacity_verified": True, "synthetic_published": False}
    if not publish:
        return result
    payload = hashlib.shake_256(b"MEDIA-STORE-01 commissioned synthetic probe").digest(65536)
    digest = hashlib.sha256(payload).hexdigest()
    status = document("/uploads/" + digest, writer)
    offset = status["offset"]
    if type(offset) is not int or not 0 <= offset <= len(payload):
        raise ValueError("Invalid upload offset")
    while offset < len(payload):
        end = min(offset + 32768, len(payload))
        result_doc = document("/uploads/" + digest, writer, method="PUT", data=payload[offset:end],
            headers={"Upload-Offset": str(offset), "Upload-Length": str(len(payload))})
        if result_doc.get("offset") != end:
            raise ValueError("Invalid upload acknowledgement")
        offset = end
    started = time.perf_counter()
    status, headers, body = request("/objects/" + digest, reader, headers={
        "Range": "bytes=123-456", "If-Range": '"' + digest + '"'}, limit=334)
    if (status != 206 or body != payload[123:457] or headers.get("ETag") != '"' + digest + '"'
            or headers.get("X-BlackBox-Store-ID") != identity
            or headers.get("Content-Range") != "bytes 123-456/65536"):
        raise ValueError("Range qualification failed")
    result.update(synthetic_published=True, range_verified=True,
                  range_ms=round((time.perf_counter() - started) * 1000, 3))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish-synthetic", action="store_true",
                        help="Create a persistent synthetic object after approval")
    args = parser.parse_args()
    try:
        result = verify(os.environ.get("BLACKBOX_DESKTOP_ORIGIN", ""),
                        os.environ.get("BLACKBOX_DESKTOP_STORE_ID", ""),
                        os.environ.get("BLACKBOX_DESKTOP_READ_TOKEN", ""),
                        os.environ.get("BLACKBOX_DESKTOP_WRITE_TOKEN"),
                        os.environ.get("BLACKBOX_DESKTOP_CA_FILE"), args.publish_synthetic)
    except (OSError, ValueError, KeyError, urllib.error.URLError):
        raise SystemExit("Origin qualification failed. Check TLS, identity and scoped configuration.")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
