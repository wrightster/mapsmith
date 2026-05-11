"""
Mapsmith local server.

stdlib http.server, single thread, single user. Binds 127.0.0.1:8770. Serves
the API + the Vite-built SPA from web/dist/, so the preview iframe shares an
origin (no CORS, no SSE pain).

Run:
    python -m server.mapsmith_server
"""
from __future__ import annotations

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from server import routes
from server.pubsub import Hub

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = ROOT.parent          # /Users/mw/Projects/github/maps
RUNTIME_DIR = ROOT / "runtime"
WEB_DIST = ROOT / "web" / "dist"
WEB_SRC = ROOT / "web"

PORT = 8770

REGISTRY = routes.ProjectRegistry(WORKSPACE)
HUB = Hub()


# ──────────────────────────────────────────────────────────────────
# Route table
# ──────────────────────────────────────────────────────────────────


Route = tuple[str, re.Pattern, Callable[..., None]]

ROUTE_TABLE: list[Route] = [
    ("GET",    re.compile(r"^/api/suggest-path/?$"),
     lambda h, **kw: routes.suggest_path(h, REGISTRY)),
    ("GET",    re.compile(r"^/api/settings/?$"),
     lambda h, **kw: routes.get_settings(h, REGISTRY)),
    ("PUT",    re.compile(r"^/api/settings/?$"),
     lambda h, **kw: routes.put_settings(h, REGISTRY)),
    ("GET",    re.compile(r"^/api/recent-projects/?$"),
     lambda h, **kw: routes.list_recent_projects(h, REGISTRY)),
    ("POST",   re.compile(r"^/api/slugify/?$"),
     lambda h, **kw: routes.slugify_name(h, REGISTRY)),
    ("GET",    re.compile(r"^/api/processes/?$"),
     lambda h, **kw: routes.list_processes(h, REGISTRY)),
    ("POST",   re.compile(r"^/api/processes/(?P<name>[a-z]+)/?$"),
     lambda h, name, **kw: routes.act_process(h, REGISTRY, name)),
    ("POST",   re.compile(r"^/api/pick-folder/?$"),
     lambda h, **kw: routes.pick_folder(h, REGISTRY)),
    ("POST",   re.compile(r"^/api/pick-file/?$"),
     lambda h, **kw: routes.pick_file(h, REGISTRY)),
    ("POST",   re.compile(r"^/api/reveal-in-finder/?$"),
     lambda h, **kw: routes.reveal_in_finder(h, REGISTRY)),
    ("GET",    re.compile(r"^/api/projects/?$"),
     lambda h, **kw: routes.list_projects(h, REGISTRY)),
    ("POST",   re.compile(r"^/api/projects/?$"),
     lambda h, **kw: routes.open_or_create_project(h, REGISTRY, RUNTIME_DIR)),
    ("GET",    re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/?$"),
     lambda h, pid, **kw: routes.get_project(h, REGISTRY, pid)),
    ("PUT",    re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/?$"),
     lambda h, pid, **kw: routes.put_project(h, REGISTRY, pid, HUB)),
    ("POST",   re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/import/?$"),
     lambda h, pid, **kw: routes.import_source(h, REGISTRY, pid)),
    ("POST",   re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/import-rules/?$"),
     lambda h, pid, **kw: routes.update_import_rules(h, REGISTRY, pid)),
    ("POST",   re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/ingest-plat/?$"),
     lambda h, pid, **kw: routes.ingest_plat(h, REGISTRY, pid, HUB)),
    ("POST",   re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/polygonize/?$"),
     lambda h, pid, **kw: routes.polygonize(h, REGISTRY, pid)),
    ("POST",   re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/polygonize/union/?$"),
     lambda h, pid, **kw: routes.polygonize_union(h, REGISTRY, pid)),
    ("POST",   re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/upload-source/?$"),
     lambda h, pid, **kw: routes.upload_source(h, REGISTRY, pid)),
    ("GET",    re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/events/?$"),
     lambda h, pid, **kw: routes.events(h, REGISTRY, HUB, pid)),
    ("GET",    re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/derived/(?P<kind>svg|csv|css|html)/?$"),
     lambda h, pid, kind, **kw: routes.derived(h, REGISTRY, pid, RUNTIME_DIR, kind)),
    ("GET",    re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/preview/?(?P<rel>.*)$"),
     lambda h, pid, rel, **kw: routes.preview(h, REGISTRY, pid, RUNTIME_DIR, rel)),
    ("POST",   re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/publish/?$"),
     lambda h, pid, **kw: routes.publish_stage(h, REGISTRY, pid, RUNTIME_DIR)),
    ("POST",   re.compile(r"^/api/projects/(?P<pid>[a-f0-9]+)/publish/commit/?$"),
     lambda h, pid, **kw: routes.publish_commit(h, REGISTRY, pid, RUNTIME_DIR, HUB)),
]


class Handler(BaseHTTPRequestHandler):
    server_version = "Mapsmith/0.1"

    # ── helpers used by routes ──
    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        body = self.rfile.read(length)
        return json.loads(body.decode("utf-8"))

    def send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._no_cache_headers()
        self.end_headers()
        self.wfile.write(body)

    def send_bytes(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self._no_cache_headers()
        self.end_headers()
        self.wfile.write(body)

    def _no_cache_headers(self) -> None:
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")

    # ── dispatch ──
    def _dispatch(self, method: str) -> None:
        for m, pattern, handler in ROUTE_TABLE:
            if m != method:
                continue
            match = pattern.match(self.path.split("?", 1)[0])
            if match:
                try:
                    handler(self, **match.groupdict())
                except Exception as e:
                    import traceback
                    traceback.print_exc()
                    self.send_json(500, {"error": str(e)})
                return
        # Static fallback for the SPA bundle
        if method == "GET":
            self._serve_static()
            return
        self.send_json(404, {"error": "not found"})

    def _serve_static(self) -> None:
        rel = self.path.split("?", 1)[0].lstrip("/")
        if not rel or rel.endswith("/"):
            rel = "index.html"
        # Try the Vite dist dir first, then fall back to web/ for raw dev usage
        for base in (WEB_DIST, WEB_SRC):
            target = (base / rel).resolve()
            if not str(target).startswith(str(base.resolve())):
                self.send_json(403, {"error": "forbidden"})
                return
            if target.is_file():
                self.send_bytes(200, target.read_bytes(), routes._guess_ctype(target.name))
                return
        # SPA fallback: serve index.html for unknown routes (so client-side routes work)
        for base in (WEB_DIST, WEB_SRC):
            idx = base / "index.html"
            if idx.is_file():
                self.send_bytes(200, idx.read_bytes(), "text/html; charset=utf-8")
                return
        self.send_json(404, {"error": "no SPA bundle; run `npm run build`"})

    def do_GET(self) -> None:    self._dispatch("GET")
    def do_POST(self) -> None:   self._dispatch("POST")
    def do_PUT(self) -> None:    self._dispatch("PUT")
    def do_DELETE(self) -> None: self._dispatch("DELETE")

    def log_message(self, fmt: str, *args: Any) -> None:
        # Drop noisy GETs of the SPA bundle; keep API + non-200s
        msg = fmt % args
        if "/api/" in self.path or " 200 " not in msg:
            sys.stderr.write(f"[{self.log_date_time_string()}] {msg}\n")


def main() -> int:
    print(f"Mapsmith server")
    print(f"  workspace: {WORKSPACE}")
    print(f"  runtime:   {RUNTIME_DIR}")
    print(f"  spa:       {WEB_DIST if WEB_DIST.is_dir() else WEB_SRC}")
    print(f"  serving:   http://127.0.0.1:{PORT}/")
    print()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
