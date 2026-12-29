import json
import threading
import time
import urllib.request

from tailucas_pylib.health import HealthServer, HealthState


def test_health_state_transitions():
    state = HealthState(ready=False, healthy=True, started_at=1.0)
    assert state.snapshot()["status"] == "starting"
    state.mark_ready()
    assert state.snapshot()["status"] == "ok"
    state.mark_unhealthy("boom")
    assert state.snapshot()["status"] == "error"
    assert state.snapshot()["last_error"] == "boom"
    state.record_sample(triggered=2)
    snap = state.snapshot()
    assert snap["status"] == "ok"
    assert snap["sample_count"] == 1
    assert snap["triggered_count"] == 2
    assert snap["last_sample_age_seconds"] is not None


def test_health_server_endpoints():
    state = HealthState(ready=False)
    server = HealthServer(state=state, host="127.0.0.1", port=0)
    server.start()
    try:
        url = f"http://127.0.0.1:{server.port}/healthz"
        try:
            urllib.request.urlopen(url)
        except urllib.error.HTTPError as exc:
            assert exc.code == 503
            body = json.loads(exc.read())
        else:
            raise AssertionError("expected 503 before ready")
        assert body["status"] == "starting"

        state.mark_ready()
        with urllib.request.urlopen(url) as response:
            assert response.status == 200
            body = json.loads(response.read())
        assert body["status"] == "ok"

        for path in ("/livez", "/readyz", "/health"):
            with urllib.request.urlopen(f"http://127.0.0.1:{server.port}{path}") as response:
                assert response.status in (200, 503)
    finally:
        server.stop()