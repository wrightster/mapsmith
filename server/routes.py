"""
HTTP routes for the Mapsmith server.

Each route is a function `(handler, **path_params) -> None` that reads
self.path/headers/body and writes the response. The dispatch is wired up in
mapsmith_server.py.

Project ids are URL-safe slugs derived from the project root path; the
ProjectRegistry maps id ↔ Path on disk and persists between requests in memory.
"""
from __future__ import annotations

import dataclasses as dc
import hashlib
import json
import queue
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from server.importers import dxf as dxf_importer
from server.importers import oda
from server.importers import svg_clean
from server.pipeline import infer, publish, render
from server.pubsub import Hub
from server.schema import csv_io
from server.schema.mapsmith_schema import (
    Builder,
    ImportRule,
    Lot,
    Project,
    Shape,
    ViewBox,
    load as load_project,
    save as save_project,
)

import os as _os


def _sse_heartbeat_secs() -> float:
    """Read fresh on each /events connection so tests can shorten via env var."""
    return float(_os.environ.get("MAPSMITH_SSE_HEARTBEAT", "15"))


SETTINGS_PATH = Path.home() / ".mapsmith" / "settings.json"
DEFAULT_PROJECTS_DIRNAME = "Mapsmith Projects"


def _load_settings() -> dict[str, Any]:
    if not SETTINGS_PATH.exists():
        return {}
    try:
        return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_settings(data: dict[str, Any]) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(s: str) -> str:
    return _SLUG_RE.sub("-", s.lower()).strip("-")


class ProjectRegistry:
    """In-memory map of project_id → root path. Single-process, single-user."""

    def __init__(self, workspace_root: Path):
        self.workspace_root = workspace_root
        self._by_id: dict[str, Path] = {}

    def projects_dir(self) -> Path:
        """Resolve the configured projects directory, falling back to the default."""
        s = _load_settings()
        raw = s.get("projects_dir")
        if raw:
            return Path(raw).expanduser()
        return self.workspace_root / DEFAULT_PROJECTS_DIRNAME

    def register(self, root: Path) -> str:
        root = root.resolve()
        pid = self._id_for(root)
        self._by_id[pid] = root
        return pid

    def path(self, pid: str) -> Path | None:
        return self._by_id.get(pid)

    def list(self) -> list[dict[str, Any]]:
        out = []
        for pid, root in self._by_id.items():
            out.append({"id": pid, "root": str(root), "name": root.name})
        return out

    @staticmethod
    def _id_for(root: Path) -> str:
        return hashlib.sha1(str(root).encode()).hexdigest()[:12]


# ──────────────────────────────────────────────────────────────────
# Route handlers
# ──────────────────────────────────────────────────────────────────


def list_projects(h, registry: ProjectRegistry) -> None:
    h.send_json(200, {"projects": registry.list()})


def suggest_path(h, registry: ProjectRegistry) -> None:
    """Default path = next non-existing 'new-project[-N]' under the projects dir."""
    base = registry.projects_dir()
    candidate = base / "new-project"
    i = 1
    while candidate.exists():
        candidate = base / f"new-project-{i}"
        i += 1
    h.send_json(200, {"path": str(candidate)})


def get_settings(h, registry: ProjectRegistry) -> None:
    """GET /api/settings — returns persisted settings, filling in defaults."""
    s = _load_settings()
    s["projects_dir"] = str(registry.projects_dir())
    h.send_json(200, s)


def put_settings(h, registry: ProjectRegistry) -> None:
    """PUT /api/settings — body: {projects_dir?: str}. Creates the dir if missing."""
    body = h.read_json()
    s = _load_settings()
    if "projects_dir" in body:
        raw = (body.get("projects_dir") or "").strip()
        if not raw:
            h.send_json(400, {"error": "projects_dir cannot be empty"})
            return
        p = Path(raw).expanduser().resolve()
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            h.send_json(400, {"error": f"could not create directory: {e}"})
            return
        s["projects_dir"] = str(p)
    _save_settings(s)
    h.send_json(200, {"projects_dir": str(registry.projects_dir())})


def list_recent_projects(h, registry: ProjectRegistry) -> None:
    """GET /api/recent-projects — five most-recently-modified projects in projects_dir.

    A project is any subdirectory containing `mapsmith.json`. Each entry returns
    {path, name, display_name, mtime}. Missing/unreadable directories return [].
    """
    base = registry.projects_dir()
    out: list[dict[str, Any]] = []
    if base.is_dir():
        for child in base.iterdir():
            if not child.is_dir():
                continue
            ms = child / "mapsmith.json"
            if not ms.is_file():
                continue
            try:
                data = json.loads(ms.read_text(encoding="utf-8"))
                display = data.get("display_name") or data.get("name") or child.name
                name = data.get("name") or child.name
            except (OSError, ValueError):
                display = child.name
                name = child.name
            out.append({
                "path": str(child),
                "name": name,
                "display_name": display,
                "mtime": ms.stat().st_mtime,
            })
    out.sort(key=lambda r: r["mtime"], reverse=True)
    h.send_json(200, {"projects_dir": str(base), "projects": out[:5]})


def slugify_name(h, registry: ProjectRegistry) -> None:
    """POST /api/slugify — body: {name}. Returns {slug}. Used by the create form."""
    body = h.read_json()
    h.send_json(200, {"slug": _slugify(body.get("name", ""))})


def list_processes(h, registry: ProjectRegistry) -> None:
    """GET /api/processes — returns status of build/dev/python."""
    from server import processes as procs
    h.send_json(200, {"processes": procs.list_status()})


def act_process(h, registry: ProjectRegistry, name: str) -> None:
    """POST /api/processes/{name} — body: {action: start|stop|restart}."""
    from server import processes as procs
    body = h.read_json()
    action = (body.get("action") or "").strip()
    try:
        result = procs.act(name, action)
    except ValueError as e:
        h.send_json(400, {"error": str(e)})
        return
    except Exception as e:
        h.send_json(500, {"error": str(e)})
        return
    h.send_json(200, result)


def pick_folder(h, registry: ProjectRegistry) -> None:
    """Open the OS native folder picker, return the chosen path.

    macOS only (uses osascript). Body: {default_path?: str}. The picker opens
    at default_path if it exists, otherwise at the nearest existing parent.
    Returns {path} on choose, {cancelled: true} on cancel, 503 elsewhere.
    """
    if sys.platform != "darwin":
        h.send_json(503, {"error": "folder picker only implemented on macOS"})
        return
    body = h.read_json() if int(h.headers.get("Content-Length", 0)) > 0 else {}
    default_path = body.get("default_path") or str(registry.workspace_root)

    # osascript's `default location` requires an existing folder
    p = Path(default_path).expanduser()
    while not p.exists() and p != p.parent:
        p = p.parent

    prompt = body.get("prompt") or "Choose project folder"
    # Escape for AppleScript string literal
    prompt_esc = prompt.replace("\\", "\\\\").replace('"', '\\"')
    location_esc = str(p).replace("\\", "\\\\").replace('"', '\\"')
    script = (
        f'POSIX path of (choose folder with prompt "{prompt_esc}" '
        f'default location POSIX file "{location_esc}")'
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=600,
        )
    except subprocess.TimeoutExpired:
        h.send_json(504, {"error": "picker timeout"})
        return
    if result.returncode != 0:
        # User cancelled (-128) or another osascript error
        h.send_json(200, {"cancelled": True, "stderr": result.stderr.strip()})
        return
    chosen = result.stdout.strip().rstrip("/")
    h.send_json(200, {"path": chosen})


def pick_file(h, registry: ProjectRegistry) -> None:
    """POST /api/pick-file — body: {default_path?, prompt?, of_type?: [str]}.

    macOS only. of_type is a list of UTI hints (e.g. "public.svg-image"); when
    omitted, any file is accepted. Returns {path} or {cancelled: true}.
    """
    if sys.platform != "darwin":
        h.send_json(503, {"error": "file picker only implemented on macOS"})
        return
    body = h.read_json() if int(h.headers.get("Content-Length", 0)) > 0 else {}
    default_path = body.get("default_path") or str(registry.projects_dir())
    of_type = body.get("of_type") or []

    p = Path(default_path).expanduser()
    while not p.exists() and p != p.parent:
        p = p.parent

    prompt = body.get("prompt") or "Choose file"
    prompt_esc = prompt.replace("\\", "\\\\").replace('"', '\\"')
    location_esc = str(p).replace("\\", "\\\\").replace('"', '\\"')
    type_clause = ""
    if of_type:
        items = ", ".join(f'"{t}"' for t in of_type)
        type_clause = f' of type {{{items}}}'
    script = (
        f'POSIX path of (choose file with prompt "{prompt_esc}"'
        f'{type_clause} default location POSIX file "{location_esc}")'
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=600,
        )
    except subprocess.TimeoutExpired:
        h.send_json(504, {"error": "picker timeout"})
        return
    if result.returncode != 0:
        h.send_json(200, {"cancelled": True, "stderr": result.stderr.strip()})
        return
    h.send_json(200, {"path": result.stdout.strip()})


def reveal_in_finder(h, registry: ProjectRegistry) -> None:
    """Open Finder at a path. Body: {path: str}. macOS only."""
    if sys.platform != "darwin":
        h.send_json(503, {"error": "reveal only implemented on macOS"})
        return
    body = h.read_json()
    raw = body.get("path", "")
    if not raw:
        h.send_json(400, {"error": "missing 'path'"})
        return
    p = Path(raw).expanduser()
    while not p.exists() and p != p.parent:
        p = p.parent
    subprocess.run(["open", str(p)], check=False)
    h.send_json(200, {"opened": str(p)})


def open_or_create_project(h, registry: ProjectRegistry, runtime_dir: Path) -> None:
    """POST /api/projects  body: {path, mode?: 'open'|'create', name?}"""
    body = h.read_json()
    raw_path = body.get("path")
    if not raw_path:
        h.send_json(400, {"error": "missing 'path'"})
        return
    path = Path(raw_path).expanduser().resolve()
    mode = body.get("mode", "open")

    # Confine to the configured projects directory (or the legacy workspace root,
    # to keep existing projects under /maps/preserve-west-map etc. openable).
    workspace = registry.workspace_root
    projects_dir = registry.projects_dir()
    if not (_path_under(path, projects_dir) or _path_under(path, workspace)):
        h.send_json(400, {"error": f"path must be inside {projects_dir}"})
        return

    if mode == "create":
        name = body.get("name") or path.name
        path.mkdir(parents=True, exist_ok=True)
        ms_path = path / "mapsmith.json"
        if ms_path.exists():
            h.send_json(409, {"error": "mapsmith.json already exists; open instead"})
            return
        project = Project(
            name=name,
            display_name=body.get("display_name", name),
            short_name=body.get("short_name", name),
        )
        save_project(project, ms_path)
    else:
        ms_path = path / "mapsmith.json"
        if ms_path.exists():
            project = load_project(ms_path)
        else:
            try:
                project = infer.infer(path)
            except FileNotFoundError as e:
                h.send_json(404, {"error": str(e)})
                return
            save_project(project, ms_path)

    pid = registry.register(path)
    h.send_json(200, {"id": pid, "root": str(path), "project": project.to_json()})


def get_project(h, registry: ProjectRegistry, pid: str) -> None:
    root = registry.path(pid)
    if not root:
        h.send_json(404, {"error": "unknown project id"})
        return
    project = load_project(root / "mapsmith.json")
    h.send_json(200, project.to_json())


def put_project(h, registry: ProjectRegistry, pid: str, hub: Hub) -> None:
    root = registry.path(pid)
    if not root:
        h.send_json(404, {"error": "unknown project id"})
        return
    body = h.read_json()
    project = Project.from_json(body)
    save_project(project, root / "mapsmith.json")
    hub.publish(pid, "updated", {"at": datetime.now(timezone.utc).isoformat()})
    h.send_json(200, {"ok": True})


def import_source(h, registry: ProjectRegistry, pid: str) -> None:
    """POST /api/projects/{id}/import

    Body:
        {kind: 'svg'|'dxf', filename, content: <utf-8 text>}
        {kind: 'dxf'|'dwg', filename, content_b64: <base64 bytes>}

    Returns: { viewBox, candidates, layers } — `layers` is the deduped list of
    DXF/DWG source layers seen, used to drive the layer→class mapping UI.
    Existing import_rules in the project are pre-applied to candidates.
    """
    import base64

    root = registry.path(pid)
    if not root:
        h.send_json(404, {"error": "unknown project id"})
        return
    body = h.read_json()
    kind = (body.get("kind") or "svg").lower()
    fname = body.get("filename") or f"upload.{kind}"

    # Resolve content as bytes (or text for SVG)
    raw_bytes: bytes
    raw_text: str | None = None
    if "content_b64" in body and body["content_b64"]:
        raw_bytes = base64.b64decode(body["content_b64"])
    elif "content" in body and body["content"]:
        raw_text = body["content"]
        raw_bytes = raw_text.encode("utf-8")
    else:
        h.send_json(400, {"error": "missing content (or content_b64)"})
        return

    # Cache the raw upload
    cache_dir = root / ".mapsmith" / "imports" / "raw"
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / fname).write_bytes(raw_bytes)

    # Load project to apply import_rules
    project = load_project(root / "mapsmith.json")

    # Optional CAD tessellation override (DXF units of chord-to-arc deviation;
    # smaller = smoother curves, more points). Falls back to importer default.
    tess_raw = body.get("tess_distance")
    tess_kwargs: dict = {}
    if tess_raw is not None:
        try:
            tess_kwargs["tessellation_distance"] = float(tess_raw)
        except (TypeError, ValueError):
            h.send_json(400, {"error": "tess_distance must be a number"})
            return

    if kind == "svg":
        text = raw_text or raw_bytes.decode("utf-8", errors="replace")
        result = svg_clean.parse_candidates(text)
    elif kind == "dxf":
        result = dxf_importer.parse_dxf_bytes(raw_bytes, **tess_kwargs)
        dxf_importer.apply_import_rules(result.candidates, project.import_rules)
    elif kind == "dwg":
        try:
            dxf_bytes = oda.dwg_to_dxf(raw_bytes)
        except oda.ODAUnavailable as e:
            h.send_json(422, {
                "error": str(e),
                "code": "oda_missing",
                "hint": "Install ODA File Converter (free), or upload a DXF instead.",
            })
            return
        # Cache the converted DXF
        conv_dir = root / ".mapsmith" / "imports" / "converted"
        conv_dir.mkdir(parents=True, exist_ok=True)
        (conv_dir / (Path(fname).stem + ".dxf")).write_bytes(dxf_bytes)
        result = dxf_importer.parse_dxf_bytes(dxf_bytes, **tess_kwargs)
        dxf_importer.apply_import_rules(result.candidates, project.import_rules)
    else:
        h.send_json(415, {"error": f"unsupported kind {kind!r}"})
        return

    layers = sorted({c.source_layer for c in result.candidates if c.source_layer})
    candidates = [_candidate_to_dict(c) for c in result.candidates]

    h.send_json(200, {
        "viewBox": dc.asdict(result.viewBox) if result.viewBox else None,
        "candidates": candidates,
        "layers": layers,
    })


def upload_source(h, registry: ProjectRegistry, pid: str) -> None:
    """POST /api/projects/{id}/upload-source

    Body: {kind: 'plat-pdf'|'survey-dxf', filename: str, content_b64: str}

    Writes the file under <project>/.mapsmith/imports/{kind}/{filename} and
    returns its absolute path so the caller (ingest-plat) can consume it.
    Used by the drag-and-drop flow in the Ingest panel where the browser
    has a File but not a server-local path.
    """
    import base64
    import re as _re

    root = registry.path(pid)
    if not root:
        h.send_json(404, {"error": "unknown project id"})
        return
    body = h.read_json()
    kind = (body.get("kind") or "").strip()
    if kind not in {"plat-pdf", "survey-dxf"}:
        h.send_json(400, {"error": f"unknown kind {kind!r}; expected plat-pdf or survey-dxf"})
        return
    raw_name = body.get("filename") or ""
    content_b64 = body.get("content_b64") or ""
    if not raw_name or not content_b64:
        h.send_json(400, {"error": "filename and content_b64 are required"})
        return

    # Sanitize the filename: keep only basename, restrict to a safe charset,
    # never let path components like '..' or '/' through.
    base = Path(raw_name).name
    safe = _re.sub(r"[^A-Za-z0-9._-]+", "_", base) or "upload.bin"
    target_dir = root / ".mapsmith" / "imports" / kind
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / safe
    try:
        target_path.write_bytes(base64.b64decode(content_b64))
    except (ValueError, OSError) as exc:
        h.send_json(400, {"error": f"could not decode/write upload: {exc}"})
        return

    h.send_json(200, {"path": str(target_path.resolve()), "filename": safe})


def ingest_plat(h, registry: ProjectRegistry, pid: str, hub: Hub) -> None:
    """POST /api/projects/{id}/ingest-plat

    Body: {pdf_path: str, dxf_path: str, ocr_dpi?: int, min_stroke?: float, snap?: float}

    Runs the plat+DXF ingest pipeline against the supplied paths (server-local
    absolute paths; we're single-user/single-host) and merges the matched lots
    + pending-lot markers into the project's mapsmith.json. Existing ingest
    output is replaced so re-running is safe.

    The two files must be readable by the server process. The PDF is the
    recorded plat (closed lot polygons as vector paths), the DXF is the
    survey CAD with C-PROP-LOTNUM MTEXT labels.
    """
    root = registry.path(pid)
    if not root:
        h.send_json(404, {"error": "unknown project id"})
        return
    body = h.read_json()
    pdf_path_raw = body.get("pdf_path")
    dxf_path_raw = body.get("dxf_path")
    if not pdf_path_raw or not dxf_path_raw:
        h.send_json(400, {"error": "pdf_path and dxf_path are required"})
        return
    pdf_path = Path(pdf_path_raw).expanduser()
    dxf_path = Path(dxf_path_raw).expanduser()
    if not pdf_path.is_file():
        h.send_json(400, {"error": f"pdf not found: {pdf_path}"})
        return
    if not dxf_path.is_file():
        h.send_json(400, {"error": f"dxf not found: {dxf_path}"})
        return

    # Defer the heavy imports so the rest of the server starts fine without
    # shapely/pymupdf/pytesseract installed.
    from server.ingest import ingest_plat as run_ingest, apply_ingest_to_project

    try:
        result = run_ingest(
            pdf_path=pdf_path,
            dxf_path=dxf_path,
            ocr_dpi=int(body.get("ocr_dpi") or 300),
            min_stroke_width=float(body.get("min_stroke") or 0.9),
            snap_radius=float(body.get("snap") or 0.6),
        )
    except RuntimeError as exc:
        h.send_json(422, {"error": str(exc)})
        return

    project = load_project(root / "mapsmith.json")
    summary = apply_ingest_to_project(project, result)
    save_project(project, root / "mapsmith.json")
    hub.publish(pid, "updated", {"at": datetime.now(timezone.utc).isoformat(),
                                  "kind": "ingest-plat"})

    per_page = [
        {
            "page": p.page_num,
            "segments": p.n_segments,
            "polygons": p.n_polygons,
            "lot_polygons": p.n_lot_polygons,
            "ocr_labels": p.n_ocr_labels,
            "correspondences": p.n_correspondences,
            "inliers": p.n_inliers,
            "residual_ft": (None if p.transform_residual_ft == float("inf")
                            else p.transform_residual_ft),
            "matched": len(p.lots),
        }
        for p in result.pages
    ]
    h.send_json(200, {
        "ok": True,
        "summary": summary,
        "per_page": per_page,
        "dxf_label_total": result.dxf_label_total,
    })


def polygonize(h, registry: ProjectRegistry, pid: str) -> None:
    """POST /api/projects/{id}/polygonize

    Body: {
      shape_ids?: [str],          # default = every line-like shape in the project
      bbox?: [x, y, w, h],        # optional spatial filter
      extend_tolerance?: number,  # bounded line-extension radius (project units)
      snap_tolerance?: number     # endpoint snap radius (project units)
    }

    Returns the closed faces produced by polygonizing the selected shapes'
    line work. Stateless: each call re-polygonizes from scratch. The client
    holds the returned face coordinates and sends them back to /polygonize/union
    when the user commits a selection.
    """
    root = registry.path(pid)
    if not root:
        h.send_json(404, {"error": "unknown project id"})
        return
    body = h.read_json()
    project = load_project(root / "mapsmith.json")

    # Filter shapes — caller's selection if any, otherwise everything line-like.
    shape_ids = body.get("shape_ids")
    if shape_ids is not None:
        wanted = set(shape_ids)
        shapes = [s for s in project.shapes if s.id in wanted]
    else:
        shapes = list(project.shapes)

    bbox_raw = body.get("bbox")
    bbox = None
    if bbox_raw is not None:
        try:
            bbox = tuple(float(v) for v in bbox_raw)
            if len(bbox) != 4:
                raise ValueError
        except (TypeError, ValueError):
            h.send_json(400, {"error": "bbox must be [x, y, w, h]"})
            return

    try:
        extend_tol = float(body.get("extend_tolerance") or 0)
        snap_tol = float(body.get("snap_tolerance") or 0)
    except (TypeError, ValueError):
        h.send_json(400, {"error": "tolerances must be numbers"})
        return

    # Defer shapely import so the server boots without it installed.
    from server.ingest.shapebuilder import polygonize_shapes

    # Shape dicts (the dataclass has a `cls` field; the function only looks
    # at `type`, `enabled`, `geometry` so the rename doesn't matter here).
    shape_dicts = [dc.asdict(s) for s in shapes]
    try:
        faces, nodes, stats = polygonize_shapes(
            shape_dicts,
            bbox=bbox,
            extend_tolerance=extend_tol,
            snap_tolerance=snap_tol,
        )
    except Exception as exc:
        h.send_json(500, {"error": f"polygonize failed: {exc}"})
        return

    h.send_json(200, {
        "faces": [
            {
                "id": f"face-{f.index}",
                "polygon": [list(c) for c in f.polygon.exterior.coords],
                "centroid": list(f.centroid),
                "area": f.area,
            }
            for f in faces
        ],
        "nodes": [list(n) for n in nodes],
        "stats": dc.asdict(stats),
    })


def polygonize_union(h, registry: ProjectRegistry, pid: str) -> None:
    """POST /api/projects/{id}/polygonize/union

    Body: {polygons: [[[x,y], ...], ...]}

    Unions a list of polygon rings and returns the merged geometry.
    Stateless mirror of /polygonize.
    """
    root = registry.path(pid)
    if not root:
        h.send_json(404, {"error": "unknown project id"})
        return
    body = h.read_json()
    rings_raw = body.get("polygons") or []
    rings: list[list[tuple[float, float]]] = []
    for r in rings_raw:
        coords = [(float(x), float(y)) for x, y in r]
        if len(coords) >= 3:
            rings.append(coords)
    if not rings:
        h.send_json(400, {"error": "no valid polygons (need ≥3 vertices each)"})
        return

    from server.ingest.shapebuilder import union_polygons

    try:
        merged = union_polygons(rings)
    except Exception as exc:
        h.send_json(500, {"error": f"union failed: {exc}"})
        return

    # Serialize as polygon coords. Multi-piece selections come back as
    # MultiPolygon — the client must decide whether to commit each piece
    # separately or refuse.
    if merged.geom_type == "Polygon":
        out: dict[str, Any] = {
            "type": "Polygon",
            "coordinates": [list(c) for c in merged.exterior.coords],
            "holes": [[list(c) for c in r.coords] for r in merged.interiors],
        }
    elif merged.geom_type == "MultiPolygon":
        out = {
            "type": "MultiPolygon",
            "pieces": [
                {
                    "coordinates": [list(c) for c in g.exterior.coords],
                    "holes": [[list(c) for c in r.coords] for r in g.interiors],
                }
                for g in merged.geoms
            ],
        }
    else:
        h.send_json(500, {"error": f"unexpected union result: {merged.geom_type}"})
        return
    h.send_json(200, out)


def update_import_rules(h, registry: ProjectRegistry, pid: str) -> None:
    """POST /api/projects/{id}/import-rules — body: {rules: [{match, assign}, ...]}

    Replaces the project's import_rules wholesale and saves. Used by the SPA when
    the user finalizes a layer→class mapping and wants it remembered for future imports.
    """
    root = registry.path(pid)
    if not root:
        h.send_json(404, {"error": "unknown project id"})
        return
    body = h.read_json()
    rules = body.get("rules") or []
    project = load_project(root / "mapsmith.json")
    project.import_rules = [ImportRule(match=r.get("match", {}), assign=r.get("assign", {})) for r in rules]
    save_project(project, root / "mapsmith.json")
    h.send_json(200, {"ok": True, "rules": [dc.asdict(r) for r in project.import_rules]})


def derived(h, registry: ProjectRegistry, pid: str, runtime_dir: Path, kind: str) -> None:
    """GET /api/projects/{id}/derived/{kind}  where kind in svg|csv|css|html"""
    root = registry.path(pid)
    if not root:
        h.send_json(404, {"error": "unknown project id"})
        return
    project = load_project(root / "mapsmith.json")
    runtime_html = (runtime_dir / "index.html").read_text(encoding="utf-8")
    runtime_css = (runtime_dir / "map-styles.css").read_text(encoding="utf-8")
    derived = render.render(project, runtime_html, runtime_css)
    if kind == "svg":
        h.send_bytes(200, derived.svg, "image/svg+xml; charset=utf-8")
    elif kind == "csv":
        h.send_bytes(200, derived.csv.encode("utf-8"), "text/csv; charset=utf-8")
    elif kind == "css":
        h.send_bytes(200, derived.css.encode("utf-8"), "text/css; charset=utf-8")
    elif kind == "html":
        h.send_bytes(200, derived.html.encode("utf-8"), "text/html; charset=utf-8")
    else:
        h.send_json(400, {"error": f"unknown kind {kind!r}"})


def preview(h, registry: ProjectRegistry, pid: str, runtime_dir: Path, rel: str) -> None:
    """GET /api/projects/{id}/preview/...

    Serves a single-origin preview of the runtime. Routing:
      - "" or "index.html" → derived html
      - "{name}-map.svg" → derived svg
      - "{name}-lots.csv" → derived csv
      - "map-styles.css" → derived css
      - anything else → look up in <project>/public/, then runtime/
    """
    root = registry.path(pid)
    if not root:
        h.send_json(404, {"error": "unknown project id"})
        return
    project = load_project(root / "mapsmith.json")
    runtime_html = (runtime_dir / "index.html").read_text(encoding="utf-8")
    runtime_css = (runtime_dir / "map-styles.css").read_text(encoding="utf-8")

    if rel in ("", "/", "index.html"):
        d = render.render(project, runtime_html, runtime_css)
        h.send_bytes(200, d.html.encode("utf-8"), "text/html; charset=utf-8")
        return
    if rel == f"{project.name}-map.svg":
        d = render.render(project, runtime_html, runtime_css)
        h.send_bytes(200, d.svg, "image/svg+xml; charset=utf-8")
        return
    if rel == f"{project.name}-lots.csv":
        d = render.render(project, runtime_html, runtime_css)
        h.send_bytes(200, d.csv.encode("utf-8"), "text/csv; charset=utf-8")
        return
    if rel == "map-styles.css":
        d = render.render(project, runtime_html, runtime_css)
        h.send_bytes(200, d.css.encode("utf-8"), "text/css; charset=utf-8")
        return

    # Static asset fallback: project/public/, then runtime/
    safe = _safe_relpath(rel)
    if safe is None:
        h.send_json(400, {"error": "bad path"})
        return
    for base in [root / project.target_layout, runtime_dir]:
        candidate = base / safe
        if candidate.is_file():
            h.send_bytes(200, candidate.read_bytes(), _guess_ctype(candidate.name))
            return
    h.send_json(404, {"error": f"not found: {rel}"})


def publish_stage(h, registry: ProjectRegistry, pid: str, runtime_dir: Path) -> None:
    root = registry.path(pid)
    if not root:
        h.send_json(404, {"error": "unknown project id"})
        return
    project = load_project(root / "mapsmith.json")
    staged = publish.stage(project, root, runtime_dir)
    h.send_json(200, {
        "project_root": staged.project_root,
        "staging_dir": staged.staging_dir,
        "target_dir": staged.target_dir,
        "files": [dc.asdict(f) for f in staged.files],
    })


def publish_commit(h, registry: ProjectRegistry, pid: str, runtime_dir: Path, hub: Hub) -> None:
    root = registry.path(pid)
    if not root:
        h.send_json(404, {"error": "unknown project id"})
        return
    project = load_project(root / "mapsmith.json")
    staged = publish.stage(project, root, runtime_dir)
    last = publish.commit(project, root, staged)
    project.last_publish = last
    save_project(project, root / "mapsmith.json")
    hub.publish(pid, "published", {"at": last.at, "target_dir": last.target_dir})
    h.send_json(200, dc.asdict(last))


# ──────────────────────────────────────────────────────────────────
# Server-Sent Events
# ──────────────────────────────────────────────────────────────────

def events(h, registry: ProjectRegistry, hub: Hub, pid: str) -> None:
    """GET /api/projects/{id}/events — text/event-stream of project changes.

    Frames:
      event: hello   — initial frame on connect, payload {pid, subs}
      event: updated — fired after PUT /api/projects/{id}
      event: published — fired after POST /api/projects/{id}/publish/commit
      :hb            — comment-line heartbeat every SSE_HEARTBEAT_SECS

    Runs in its own thread (ThreadingHTTPServer). Closes cleanly on client
    disconnect (BrokenPipeError) without poisoning the dispatcher.
    """
    if not registry.path(pid):
        h.send_json(404, {"error": "unknown project id"})
        return

    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream; charset=utf-8")
    h.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
    h.send_header("Connection", "keep-alive")
    # Disable proxy buffering (nginx, etc.) — harmless on local dev.
    h.send_header("X-Accel-Buffering", "no")
    h.end_headers()

    q = hub.subscribe(pid)
    hb = _sse_heartbeat_secs()
    try:
        _sse_send(h, "hello", {"pid": pid, "subs": hub.subscriber_count(pid)})
        while True:
            try:
                evt = q.get(timeout=hb)
            except queue.Empty:
                h.wfile.write(b": hb\n\n")
                h.wfile.flush()
                continue
            _sse_send(h, evt.name, evt.data)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass
    finally:
        hub.unsubscribe(pid, q)


def _sse_send(h, name: str, data: Any) -> None:
    payload = "" if data is None else json.dumps(data, separators=(",", ":"))
    chunk = f"event: {name}\ndata: {payload}\n\n".encode("utf-8")
    h.wfile.write(chunk)
    h.wfile.flush()


# ──────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────

def _candidate_to_dict(c) -> dict[str, Any]:
    return {
        "id": c.id,
        "source_id": c.source_id,
        "source_class": c.source_class,
        "source_layer": c.source_layer,
        "type": c.type,
        "geometry": c.geometry,
        "bbox": list(c.bbox) if c.bbox else None,
        "centroid": list(c.centroid) if c.centroid else None,
        "inferred_class": c.inferred_class,
        "inferred_lot_id": c.inferred_lot_id,
        "text": c.text,
    }


def _path_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _safe_relpath(rel: str) -> Path | None:
    rel = rel.lstrip("/")
    if ".." in Path(rel).parts:
        return None
    return Path(rel)


_CTYPES = {
    ".svg": "image/svg+xml; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def _guess_ctype(name: str) -> str:
    for ext, ctype in _CTYPES.items():
        if name.endswith(ext):
            return ctype
    return "application/octet-stream"
