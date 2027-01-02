"""Scoped Explorer access for the optional private PhotoKit source."""
import hashlib
import hmac
import re
import secrets
import threading
import time
from pathlib import Path

from fastapi import HTTPException, Request

COOKIE = "__Host-media-source"
TTL = 3600


class SourceAccess:
    def __init__(self, hash_file: Path):
        self.hash_file = hash_file
        self.sessions = {}
        self.lock = threading.Lock()

    def _hash(self):
        try:
            value = self.hash_file.read_text(encoding="ascii").strip()
            if not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError
            return value
        except (OSError, ValueError, UnicodeError):
            raise HTTPException(503, "Source access is unavailable") from None

    def _bearer(self, request):
        if request.url.scheme != "https":
            return False
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 4096:
            return False
        return hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), self._hash())

    def allowed(self, request: Request):
        if request.url.scheme != "https":
            return False
        if request.headers.get("authorization"):
            return self._bearer(request)
        cookie = request.cookies.get(COOKIE, "")
        with self.lock:
            entry = self.sessions.get(cookie)
            if not entry or entry[0] < time.time():
                self.sessions.pop(cookie, None)
                return False
        return hmac.compare_digest(entry[1], self._hash())

    def require(self, request: Request):
        if not self.allowed(request):
            raise HTTPException(401, "PhotoKit source access required", headers={"WWW-Authenticate": "Bearer"})

    def login(self, request: Request):
        if not self._bearer(request):
            raise HTTPException(401, "Source access token required")
        if request.headers.get("origin") and request.headers["origin"].rstrip("/") != str(request.base_url).rstrip("/"):
            raise HTTPException(403, "Cross-origin session denied")
        token = secrets.token_urlsafe(32)
        with self.lock:
            now = time.time()
            self.sessions = {k: v for k, v in self.sessions.items() if v[0] > now}
            if len(self.sessions) >= 256:
                raise HTTPException(429, "Source session limit reached")
            credential = request.headers["authorization"].partition(" ")[2]
            self.sessions[token] = (now + TTL, hashlib.sha256(credential.encode()).hexdigest())
        return token

    def logout(self, request: Request):
        if request.headers.get("origin") and request.headers["origin"].rstrip("/") != str(request.base_url).rstrip("/"):
            raise HTTPException(403, "Cross-origin session denied")
        with self.lock:
            self.sessions.pop(request.cookies.get(COOKIE, ""), None)
