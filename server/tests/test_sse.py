"""Hub pub/sub + /events SSE end-to-end.

Boots a ThreadingHTTPServer on an ephemeral port wired to a fresh
ProjectRegistry + Hub, opens a streaming HTTP request to /events, and
asserts that 'hello' lands on connect and 'updated' lands after publish.
"""
from __future__ import annotations

import json
import os
import re
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from server import routes
from server.pubsub import Event, Hub


# ──────────────────────────────────────────────────────────────────
# Hub unit tests
# ──────────────────────────────────────────────────────────────────

def test_hub_publish_delivers_to_subscriber():
    hub = Hub()
    q = hub.subscribe("abc")
    hub.publish("abc", "updated", {"v": 1})
    evt = q.get(timeout=1)
    assert evt.name == "updated"
    assert evt.data == {"v": 1}


def test_hub_fanout_to_multiple_subscribers():
    hub = Hub()
    q1 = hub.subscribe("abc")
    q2 = hub.subscribe("abc")
    hub.publish("abc", "updated", None)
    assert q1.get(timeout=1).name == "updated"
    assert q2.get(timeout=1).name == "updated"


def test_hub_isolated_per_pid():
    hub = Hub()
    qa = hub.subscribe("a")
    qb = hub.subscribe("b")
    hub.publish("a", "updated", None)
    assert qa.get(timeout=1).name == "updated"
    assert qb.empty()


def test_hub_unsubscribe_stops_delivery():
    hub = Hub()
    q = hub.subscribe("abc")
    hub.unsubscribe("abc", q)
    hub.publish("abc", "updated", None)
    assert hub.subscriber_count("abc") == 0
    assert q.empty()


def test_hub_drops_when_queue_full():
    hub = Hub(max_queue=2)
    q = hub.subscribe("abc")
    for i in range(5):
        hub.publish("abc", "updated", {"i": i})
    assert q.qsize() == 2  # silently dropped 3 of 5


# ──────────────────────────────────────────────────────────────────
# /events HTTP end-to-end
# ──────────────────────────────────────────────────────────────────

@pytest.fixture
def sse_server(tmp_path: Path):
    """Spin a ThreadingHTTPServer wired to a fresh registry+hub.

    Yields (base_url, pid, hub) with a project pre-registered in tmp_path.
    """
    workspace = tmp_path
    project_root = workspace / "proj"
    project_root.mkdir()
    registry = routes.ProjectRegistry(workspace)
    pid = registry.register(project_root)
    hub = Hub()

    # Short heartbeat so tests don't wait long if a heartbeat happens.
    old_hb = os.environ.get("MAPSMITH_SSE_HEARTBEAT")
    os.environ["MAPSMITH_SSE_HEARTBEAT"] = "0.5"

    pat = re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/events/?$")

    class _SseHandler(BaseHTTPRequestHandler):
        def read_json(self):
            return {}

        def send_json(self, status, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def send_bytes(self, status, body, ctype):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            m = pat.match(self.path)
            if not m:
                self.send_json(404, {"error": "not found"})
                return
            try:
                routes.events(self, registry, hub, m.group("pid"))
            except Exception:
                pass

        def log_message(self, *a, **kw):  # silence test stderr
            pass

    class _QuietServer(ThreadingHTTPServer):
        def handle_error(self, request, client_address):  # silence benign stderr noise
            pass

    server = _QuietServer(("127.0.0.1", 0), _SseHandler)
    server.daemon_threads = True
    port = server.server_address[1]
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{port}", pid, hub
    finally:
        server.shutdown()
        server.server_close()
        if old_hb is None:
            os.environ.pop("MAPSMITH_SSE_HEARTBEAT", None)
        else:
            os.environ["MAPSMITH_SSE_HEARTBEAT"] = old_hb


def _read_sse_event(resp) -> tuple[str, str]:
    """Read one SSE event (skipping comment-line heartbeats). Returns (name, data)."""
    name = ""
    data_lines: list[str] = []
    while True:
        raw = resp.readline()
        if not raw:
            raise RuntimeError("stream closed before event")
        line = raw.decode("utf-8").rstrip("\n").rstrip("\r")
        if not line:
            if name or data_lines:
                return name, "\n".join(data_lines)
            # Blank line with no event yet (e.g. after a heartbeat) — keep reading.
            continue
        if line.startswith(":"):
            # Comment / heartbeat — skip.
            continue
        if line.startswith("event:"):
            name = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].lstrip())


def test_events_emits_hello_on_connect(sse_server):
    base, pid, hub = sse_server
    req = urllib.request.Request(f"{base}/api/projects/{pid}/events")
    resp = urllib.request.urlopen(req, timeout=5)
    try:
        assert resp.headers.get("Content-Type", "").startswith("text/event-stream")
        name, data = _read_sse_event(resp)
        assert name == "hello"
        payload = json.loads(data)
        assert payload["pid"] == pid
        assert payload["subs"] >= 1
    finally:
        resp.close()


def test_events_delivers_published_messages(sse_server):
    base, pid, hub = sse_server
    req = urllib.request.Request(f"{base}/api/projects/{pid}/events")
    resp = urllib.request.urlopen(req, timeout=5)
    try:
        # Drain the hello frame
        name, _ = _read_sse_event(resp)
        assert name == "hello"

        # Publish from the test thread; the SSE handler thread should pick it up.
        hub.publish(pid, "updated", {"why": "test"})
        name, data = _read_sse_event(resp)
        assert name == "updated"
        assert json.loads(data) == {"why": "test"}

        # Different pid → no delivery on this stream. We can't easily prove a
        # negative without blocking, so just ensure publish to other pid does
        # not increment our subscriber's queue (delivery to "other" is a no-op).
        hub.publish("other", "updated", None)
        # And one more 'updated' to our pid arrives in order.
        hub.publish(pid, "updated", {"n": 2})
        name, data = _read_sse_event(resp)
        assert name == "updated"
        assert json.loads(data) == {"n": 2}
    finally:
        resp.close()


def test_events_404_on_unknown_pid(sse_server):
    base, _pid, _hub = sse_server
    req = urllib.request.Request(f"{base}/api/projects/deadbeef/events")
    with pytest.raises(urllib.error.HTTPError) as ei:
        urllib.request.urlopen(req, timeout=5)
    assert ei.value.code == 404
