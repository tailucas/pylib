"""Small, dependency-light health endpoints for Python services.

The helpers here expose a consistent ``/healthz`` (plus ``/livez`` and
``/readyz``) response so cron-based and container health checks can share one
source of truth.  Only the standard library is used.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class HealthState:
    """Thread-safe container for the values reported by ``/healthz``."""

    def __init__(
        self,
        *,
        ready: bool = False,
        healthy: bool = True,
        started_at: float | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._ready = ready
        self._healthy = healthy
        self._started_at = started_at if started_at is not None else time.monotonic()
        self._last_sample_at: float | None = None
        self._sample_count = 0
        self._triggered_count = 0
        self._last_error: str | None = None
        self._details = dict(details or {})

    def mark_ready(self) -> None:
        with self._lock:
            self._ready = True

    def mark_not_ready(self) -> None:
        with self._lock:
            self._ready = False

    def record_sample(self, *, triggered: int = 0) -> None:
        with self._lock:
            self._last_sample_at = time.monotonic()
            self._sample_count += 1
            self._triggered_count = triggered
            self._healthy = True
            self._last_error = None

    def mark_unhealthy(self, error: str | None = None) -> None:
        with self._lock:
            self._healthy = False
            if error is not None:
                self._last_error = error

    def update_details(self, **details: Any) -> None:
        with self._lock:
            self._details.update(details)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            last_sample_age = (
                None if self._last_sample_at is None else now - self._last_sample_at
            )
            ready = self._ready
            healthy = self._healthy
            status = "ok" if (ready and healthy) else ("starting" if not ready else "error")
            return {
                "status": status,
                "ready": ready,
                "healthy": healthy,
                "uptime_seconds": now - self._started_at,
                "last_sample_age_seconds": last_sample_age,
                "sample_count": self._sample_count,
                "triggered_count": self._triggered_count,
                "last_error": self._last_error,
                "details": dict(self._details),
            }


def _handler_for(state: HealthState) -> type[BaseHTTPRequestHandler]:
    class HealthHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:  # noqa: N802 - stdlib naming
            path = self.path.split("?", 1)[0]
            if path not in {"/healthz", "/health", "/livez", "/readyz"}:
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error":"not found"}')
                return

            snapshot = state.snapshot()
            if path == "/livez":
                ok = True
            elif path == "/readyz":
                ok = snapshot["ready"]
            else:
                ok = snapshot["ready"] and snapshot["healthy"]

            body = json.dumps(snapshot).encode("utf-8")
            self.send_response(200 if ok else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return HealthHandler


class HealthServer:
    """Serve a small health endpoint from a daemon thread."""

    def __init__(
        self,
        state: HealthState,
        *,
        host: str = "127.0.0.1",
        port: int = 8080,
    ) -> None:
        self.state = state
        self.host = host
        self.port = port
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._httpd is not None:
            return
        handler = _handler_for(self.state)
        httpd = ThreadingHTTPServer((self.host, self.port), handler)
        httpd.daemon_threads = True
        thread = threading.Thread(
            target=httpd.serve_forever,
            name="health-server",
            daemon=True,
        )
        thread.start()
        self._httpd = httpd
        self._thread = thread
        self.port = httpd.server_port

    def stop(self) -> None:
        httpd = self._httpd
        if httpd is None:
            return
        httpd.shutdown()
        httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._httpd = None
        self._thread = None