"""Bounded, process-local aggregates with OpenTelemetry HTTP attribute names."""
import threading
import time

BUCKETS = (.005, .01, .025, .05, .075, .1, .25, .5, .75, 1, 2.5, 5, 10, 30, 120)
ROUTES = {
    "capacity": "/api/blackbox/v1/capacity",
    "metrics": "/api/blackbox/v1/metrics",
    "uploads": "/api/blackbox/v1/uploads/{sha256}",
    "objects": "/api/blackbox/v1/objects/{sha256}",
}


def route_name(path):
    parts = path.split("/")
    if len(parts) == 5 and parts[:4] == ["", "api", "blackbox", "v1"]:
        return ROUTES.get(parts[4], "unmatched") if parts[4] in ("capacity", "metrics") else "unmatched"
    if len(parts) == 6 and parts[:4] == ["", "api", "blackbox", "v1"]:
        return ROUTES.get(parts[4], "unmatched") if parts[4] in ("uploads", "objects") else "unmatched"
    return "unmatched"


class Aggregates:
    def __init__(self):
        self._lock = threading.Lock()
        self._values = {}

    def record(self, route, method, status, duration, received, sent, interrupted):
        key = (route, method, status, interrupted)
        with self._lock:
            value = self._values.setdefault(key, {"count": 0, "duration_sum_seconds": 0.,
                "duration_buckets": [0] * (len(BUCKETS) + 1),
                "http.request.body.size": 0, "http.response.body.size": 0})
            value["count"] += 1
            value["duration_sum_seconds"] += duration
            for i, bound in enumerate(BUCKETS):
                if duration <= bound:
                    value["duration_buckets"][i] += 1
            value["duration_buckets"][-1] += 1
            value["http.request.body.size"] += received
            value["http.response.body.size"] += sent

    def snapshot(self):
        with self._lock:
            rows = [{"http.route": route, "http.request.method": method,
                     "http.response.status_code": status, "interrupted": interrupted,
                     "http.server.request.duration": {
                         "count": value["count"], "sum_seconds": round(value["duration_sum_seconds"], 6),
                         "cumulative_buckets": list(value["duration_buckets"])},
                     "http.request.body.size": value["http.request.body.size"],
                     "http.response.body.size": value["http.response.body.size"]}
                    for (route, method, status, interrupted), value in self._values.items()]
        return {"scope": "process", "duration_bucket_seconds": [*BUCKETS, "+Inf"], "series": rows}


aggregates = Aggregates()


class BlackBoxTelemetry:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = time.perf_counter()
        status, received, sent, finished = 500, 0, 0, False
        method = scope.get("method", "OTHER")
        if method not in ("GET", "HEAD", "PUT", "POST", "OPTIONS"):
            method = "OTHER"

        async def observe_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
            return message

        async def observe_send(message):
            nonlocal status, sent, finished
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                sent += len(message.get("body", b""))
                if not message.get("more_body", False):
                    finished = True
            await send(message)

        try:
            await self.app(scope, observe_receive, observe_send)
        finally:
            aggregates.record(route_name(scope.get("path", "")), method, status,
                              time.perf_counter() - started, received, sent, not finished)
