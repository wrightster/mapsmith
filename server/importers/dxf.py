"""
DXF → candidate-shape extraction via ezdxf.

Each DXF entity becomes one SVG-shape Candidate, tagged with its DXF layer name
in `source_layer`. The SPA's import wizard uses these layer names to bulk-assign
runtime classes via `import_rules[]` in mapsmith.json.

DXF Y axis grows up; SVG Y grows down. Every coordinate is Y-flipped here.
"""
from __future__ import annotations

import io
import tempfile
from pathlib import Path

import ezdxf
from ezdxf import path as ezpath

from server.importers.svg_clean import Candidate, ImportResult, ViewBoxRaw


def parse_dxf_bytes(data: bytes, tessellation_distance: float = 0.05) -> ImportResult:
    """Parse a DXF blob (any encoding ezdxf supports) into candidate shapes."""
    # ezdxf.read() prefers a real file. Round-trip through a temp file so we get
    # consistent encoding handling (DXF can be ASCII or DXF binary).
    with tempfile.NamedTemporaryFile(suffix=".dxf", delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name
    try:
        doc = ezdxf.readfile(tmp_path)
    finally:
        Path(tmp_path).unlink(missing_ok=True)
    return _parse_doc(doc, tessellation_distance)


def parse_dxf_file(path: Path, tessellation_distance: float = 0.05) -> ImportResult:
    return _parse_doc(ezdxf.readfile(str(path)), tessellation_distance)


def _parse_doc(doc, tess_dist: float) -> ImportResult:
    msp = doc.modelspace()
    candidates: list[Candidate] = []
    counter = 0
    minx = miny = float("inf")
    maxx = maxy = -float("inf")

    for entity in msp:
        counter += 1
        layer = entity.dxf.layer if hasattr(entity.dxf, "layer") else ""
        kind = entity.dxftype()
        sid = f"{kind.lower()}-{counter:04d}"
        try:
            cand = _entity_to_candidate(entity, sid, layer, tess_dist)
        except Exception:
            continue
        if not cand:
            continue
        candidates.append(cand)
        if cand.bbox:
            x, y, w, h = cand.bbox
            minx = min(minx, x)
            miny = min(miny, y)
            maxx = max(maxx, x + w)
            maxy = max(maxy, y + h)

    if minx == float("inf"):
        vb = ViewBoxRaw(0.0, 0.0, 1000.0, 1000.0)
    else:
        pad = float(max(maxx - minx, maxy - miny)) * 0.02
        vb = ViewBoxRaw(
            x=float(minx - pad),
            y=float(miny - pad),
            w=float((maxx - minx) + 2 * pad),
            h=float((maxy - miny) + 2 * pad),
        )
    return ImportResult(viewBox=vb, candidates=candidates)


def distinct_layers(result: ImportResult) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for c in result.candidates:
        if c.source_layer and c.source_layer not in seen:
            seen.add(c.source_layer)
            out.append(c.source_layer)
    return out


# ──────────────────────────────────────────────────────────────────
# Per-entity converters
# ──────────────────────────────────────────────────────────────────

def _entity_to_candidate(entity, sid: str, layer: str, tess: float) -> Candidate | None:
    kind = entity.dxftype()
    if kind == "LWPOLYLINE":
        return _from_lwpolyline(entity, sid, layer, tess)
    if kind == "POLYLINE":
        return _from_polyline(entity, sid, layer, tess)
    if kind == "LINE":
        return _from_line(entity, sid, layer)
    if kind == "CIRCLE":
        return _from_circle(entity, sid, layer)
    if kind in ("ARC", "SPLINE", "ELLIPSE"):
        return _from_path_entity(entity, sid, layer, tess)
    if kind == "TEXT":
        return _from_text(entity, sid, layer)
    if kind == "MTEXT":
        return _from_mtext(entity, sid, layer)
    return None


def _from_lwpolyline(entity, sid: str, layer: str, tess: float) -> Candidate | None:
    # Route through ezdxf's path module so bulge-encoded arcs (cul-de-sacs,
    # curved frontage) tessellate to a smooth polyline instead of collapsing
    # to chords between vertices.
    pts = [(v.x, -v.y) for v in ezpath.make_path(entity).flattening(distance=tess)]
    if not pts:
        return None
    bbox = _bbox(pts)
    closed = bool(entity.closed) and len(pts) >= 3
    typ = "polygon" if closed else "polyline"
    return Candidate(
        id=sid, source_id=None, source_class=None, source_layer=layer,
        type=typ, geometry={"points": _fmt_points(pts)},
        bbox=bbox, centroid=_centroid_of(bbox),
        inferred_class=None, inferred_lot_id=None, text=None,
    )


def _from_polyline(entity, sid: str, layer: str, tess: float) -> Candidate | None:
    # Same bulge handling as LWPOLYLINE; legacy POLYLINE vertices can also
    # carry bulge values.
    pts = [(v.x, -v.y) for v in ezpath.make_path(entity).flattening(distance=tess)]
    if not pts:
        return None
    bbox = _bbox(pts)
    closed = bool(getattr(entity, "is_closed", False)) and len(pts) >= 3
    typ = "polygon" if closed else "polyline"
    return Candidate(
        id=sid, source_id=None, source_class=None, source_layer=layer,
        type=typ, geometry={"points": _fmt_points(pts)},
        bbox=bbox, centroid=_centroid_of(bbox),
        inferred_class=None, inferred_lot_id=None, text=None,
    )


def _from_line(entity, sid: str, layer: str) -> Candidate:
    s = entity.dxf.start
    e = entity.dxf.end
    x1, y1, x2, y2 = float(s.x), float(-s.y), float(e.x), float(-e.y)
    bbox = (min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))
    return Candidate(
        id=sid, source_id=None, source_class=None, source_layer=layer,
        type="line",
        geometry={"x1": x1, "y1": y1, "x2": x2, "y2": y2},
        bbox=bbox, centroid=((x1 + x2) / 2, (y1 + y2) / 2),
        inferred_class=None, inferred_lot_id=None, text=None,
    )


def _from_circle(entity, sid: str, layer: str) -> Candidate:
    cx = float(entity.dxf.center.x)
    cy = float(-entity.dxf.center.y)
    r = float(entity.dxf.radius)
    return Candidate(
        id=sid, source_id=None, source_class=None, source_layer=layer,
        type="circle",
        geometry={"cx": cx, "cy": cy, "r": r},
        bbox=(cx - r, cy - r, 2 * r, 2 * r),
        centroid=(cx, cy),
        inferred_class=None, inferred_lot_id=None, text=None,
    )


def _from_path_entity(entity, sid: str, layer: str, tess: float) -> Candidate | None:
    """ARC, SPLINE, ELLIPSE → tessellated polyline."""
    p = ezpath.make_path(entity)
    pts = [(v.x, -v.y) for v in p.flattening(distance=tess)]
    if not pts:
        return None
    bbox = _bbox(pts)
    return Candidate(
        id=sid, source_id=None, source_class=None, source_layer=layer,
        type="polyline", geometry={"points": _fmt_points(pts)},
        bbox=bbox, centroid=_centroid_of(bbox),
        inferred_class=None, inferred_lot_id=None, text=None,
    )


def _from_text(entity, sid: str, layer: str) -> Candidate:
    x = float(entity.dxf.insert.x)
    y = float(-entity.dxf.insert.y)
    h = float(entity.dxf.height or 1.0)
    rot = -float(entity.dxf.rotation or 0.0)
    text = entity.dxf.text or ""
    geom: dict = {"x": x, "y": y}
    if abs(rot) > 1e-6:
        geom["transform"] = f"rotate({_fmt(rot)} {_fmt(x)} {_fmt(y)})"
    return Candidate(
        id=sid, source_id=None, source_class=None, source_layer=layer,
        type="text", geometry=geom,
        bbox=(x - h, y - h, 2 * h, 2 * h),
        centroid=(x, y),
        inferred_class=None, inferred_lot_id=None, text=text,
    )


def _from_mtext(entity, sid: str, layer: str) -> Candidate:
    x = float(entity.dxf.insert.x)
    y = float(-entity.dxf.insert.y)
    h = float(getattr(entity.dxf, "char_height", 1.0))
    rot = -float(getattr(entity.dxf, "rotation", 0.0))
    text = (entity.text or "").replace("\\P", "\n")
    geom: dict = {"x": x, "y": y}
    if abs(rot) > 1e-6:
        geom["transform"] = f"rotate({_fmt(rot)} {_fmt(x)} {_fmt(y)})"
    return Candidate(
        id=sid, source_id=None, source_class=None, source_layer=layer,
        type="text", geometry=geom,
        bbox=(x - h, y - h, 2 * h, 2 * h),
        centroid=(x, y),
        inferred_class=None, inferred_lot_id=None, text=text,
    )


# ──────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────

def _bbox(pts):
    xs = [float(p[0]) for p in pts]
    ys = [float(p[1]) for p in pts]
    return (
        float(min(xs)), float(min(ys)),
        float(max(xs) - min(xs)), float(max(ys) - min(ys)),
    )


def _centroid_of(bbox):
    if not bbox:
        return None
    return (float(bbox[0] + bbox[2] / 2), float(bbox[1] + bbox[3] / 2))


def _fmt(n) -> str:
    n = float(n)
    if abs(n - round(n)) < 1e-9:
        return str(int(round(n)))
    return f"{n:.6g}"


def _fmt_points(pts) -> str:
    return " ".join(f"{_fmt(x)},{_fmt(y)}" for x, y in pts)


# ──────────────────────────────────────────────────────────────────
# Rule application
# ──────────────────────────────────────────────────────────────────

def apply_import_rules(candidates: list[Candidate], rules: list) -> None:
    """Mutate candidates in place: set inferred_class from layer-matching rules."""
    for c in candidates:
        for rule in rules:
            match = getattr(rule, "match", None) or rule.get("match", {})
            assign = getattr(rule, "assign", None) or rule.get("assign", {})
            if not match or not assign:
                continue
            layer = match.get("source_layer")
            if layer and layer == c.source_layer:
                if "class" in assign:
                    c.inferred_class = assign["class"]
                break
