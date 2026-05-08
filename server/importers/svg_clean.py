"""
SVG → candidate-shape extraction.

Pure library: takes an SVG string, returns an ImportResult with:
  - viewBox        — parsed
  - candidates     — every shape found, with id, type, geometry,
                     source_class, source_layer (group ancestry), bbox, centroid

Ports the namespace-stripping and lot-id normalization logic from
`preserve-west-map/cleanup_svg.py` and reshapes it as a non-mutating reader.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from lxml import etree

NS = "http://www.w3.org/2000/svg"
NSD = "{" + NS + "}"

SHAPE_TAGS = {"polygon", "path", "rect", "polyline", "circle", "ellipse", "line", "text"}

# Inkscape / AI layer-label attributes worth surfacing as source_layer
LAYER_ATTRS = (
    "{http://www.inkscape.org/namespaces/inkscape}label",
    "{http://www.inkscape.org/namespaces/inkscape}groupmode",
)


@dataclass
class ViewBoxRaw:
    x: float
    y: float
    w: float
    h: float


@dataclass
class Candidate:
    id: str               # stable id; either source id or synthesized
    source_id: str | None
    source_class: str | None
    source_layer: str | None  # nearest-ancestor group id/inkscape:label
    type: str             # polygon | polyline | path | rect | circle | ellipse | line | text
    geometry: dict[str, Any]
    bbox: tuple[float, float, float, float] | None  # (x, y, w, h)
    centroid: tuple[float, float] | None
    inferred_class: str | None  # best guess from data-type / class hints
    inferred_lot_id: str | None
    text: str | None      # only set for type == "text"


@dataclass
class ImportResult:
    viewBox: ViewBoxRaw | None
    candidates: list[Candidate] = field(default_factory=list)


# ──────────────────────────────────────────────────────────────────
# Public API
# ──────────────────────────────────────────────────────────────────

def parse_candidates(svg_text: str | bytes) -> ImportResult:
    if isinstance(svg_text, str):
        data = svg_text.encode("utf-8")
    else:
        data = svg_text
    root = etree.fromstring(data, parser=etree.XMLParser(recover=True, remove_comments=True))
    vb = _parse_viewbox(root.get("viewBox"))

    candidates: list[Candidate] = []
    seen_ids: set[str] = set()
    counter = 0

    for el in root.iter():
        tag = _local(el.tag)
        if tag not in SHAPE_TAGS:
            continue

        source_id = el.get("id") or None
        source_class = el.get("class") or None
        layer = _nearest_layer(el)

        # Stable id: prefer source id; else synthesize a deterministic one.
        if source_id and source_id not in seen_ids:
            sid = source_id
        else:
            counter += 1
            sid = f"shape-{counter:04d}"
            while sid in seen_ids:
                counter += 1
                sid = f"shape-{counter:04d}"
        seen_ids.add(sid)

        geom, bbox, centroid = _extract_geometry(el, tag)
        text = _text_content(el) if tag == "text" else None

        inferred_class, inferred_lot_id = _infer_class(el, source_class, source_id)

        candidates.append(Candidate(
            id=sid,
            source_id=source_id,
            source_class=source_class,
            source_layer=layer,
            type=tag,
            geometry=geom,
            bbox=bbox,
            centroid=centroid,
            inferred_class=inferred_class,
            inferred_lot_id=inferred_lot_id,
            text=text,
        ))

    return ImportResult(viewBox=vb, candidates=candidates)


# ──────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────

def _local(tag: Any) -> str | None:
    if not isinstance(tag, str):
        return None
    return tag.replace(NSD, "") if tag.startswith(NSD) else tag


def _parse_viewbox(s: str | None) -> ViewBoxRaw | None:
    if not s:
        return None
    parts = s.replace(",", " ").split()
    if len(parts) != 4:
        return None
    try:
        return ViewBoxRaw(*[float(p) for p in parts])
    except ValueError:
        return None


def _nearest_layer(el: etree._Element) -> str | None:
    """Walk up parents looking for a meaningful group id or inkscape:label."""
    cur = el.getparent()
    while cur is not None:
        if _local(cur.tag) == "g":
            for attr in LAYER_ATTRS:
                v = cur.get(attr)
                if v:
                    return v
            gid = cur.get("id")
            if gid and not gid.startswith(("svg", "layer", "g")):
                return gid
        cur = cur.getparent()
    return None


_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")


def parse_points(s: str) -> list[tuple[float, float]]:
    """Parse a points string ('x1,y1 x2,y2 ...' or 'x1 y1 x2 y2 ...') into pairs."""
    nums = [float(m.group(0)) for m in _NUM_RE.finditer(s or "")]
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]


def _extract_geometry(el: etree._Element, tag: str) -> tuple[dict, tuple[float, float, float, float] | None, tuple[float, float] | None]:
    g: dict[str, Any] = {}
    bbox: tuple[float, float, float, float] | None = None
    centroid: tuple[float, float] | None = None

    if tag in ("polygon", "polyline"):
        pts_str = el.get("points", "")
        g["points"] = pts_str.strip()
        pts = parse_points(pts_str)
        if pts:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            bbox = (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
            if tag == "polygon":
                centroid = polygon_centroid(pts) or _bbox_center(bbox)
            else:
                centroid = _bbox_center(bbox)
    elif tag == "path":
        g["d"] = (el.get("d") or "").strip()
    elif tag == "rect":
        x = float(el.get("x", 0))
        y = float(el.get("y", 0))
        w = float(el.get("width", 0))
        h = float(el.get("height", 0))
        g.update({"x": x, "y": y, "width": w, "height": h})
        bbox = (x, y, w, h)
        centroid = (x + w / 2, y + h / 2)
    elif tag == "circle":
        cx = float(el.get("cx", 0))
        cy = float(el.get("cy", 0))
        r = float(el.get("r", 0))
        g.update({"cx": cx, "cy": cy, "r": r})
        bbox = (cx - r, cy - r, 2 * r, 2 * r)
        centroid = (cx, cy)
    elif tag == "ellipse":
        cx = float(el.get("cx", 0))
        cy = float(el.get("cy", 0))
        rx = float(el.get("rx", 0))
        ry = float(el.get("ry", 0))
        g.update({"cx": cx, "cy": cy, "rx": rx, "ry": ry})
        bbox = (cx - rx, cy - ry, 2 * rx, 2 * ry)
        centroid = (cx, cy)
    elif tag == "line":
        x1 = float(el.get("x1", 0))
        y1 = float(el.get("y1", 0))
        x2 = float(el.get("x2", 0))
        y2 = float(el.get("y2", 0))
        g.update({"x1": x1, "y1": y1, "x2": x2, "y2": y2})
        bbox = (min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))
        centroid = ((x1 + x2) / 2, (y1 + y2) / 2)
    elif tag == "text":
        x = el.get("x")
        y = el.get("y")
        if x is not None and y is not None:
            try:
                cx, cy = float(x), float(y)
                centroid = (cx, cy)
            except ValueError:
                pass
        if el.get("transform"):
            g["transform"] = el.get("transform")

    if el.get("transform") and "transform" not in g:
        g["transform"] = el.get("transform")

    return g, bbox, centroid


def polygon_centroid(pts: list[tuple[float, float]]) -> tuple[float, float] | None:
    """Geometric centroid of a polygon. Returns None if points are degenerate."""
    if len(pts) < 3:
        return None
    a = 0.0
    cx = 0.0
    cy = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        cross = x0 * y1 - x1 * y0
        a += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    a *= 0.5
    if abs(a) < 1e-9:
        # collinear; fall back to mean of vertices
        return (sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n)
    return (cx / (6 * a), cy / (6 * a))


def _bbox_center(bbox: tuple[float, float, float, float]) -> tuple[float, float]:
    return (bbox[0] + bbox[2] / 2, bbox[1] + bbox[3] / 2)


def _text_content(el: etree._Element) -> str:
    return "".join(el.itertext()).strip()


# Known runtime classes; if one shows up in the source `class` attribute, take it.
KNOWN_RUNTIME_CLASSES = {
    "lot", "road-fill", "road-interior", "road-edge",
    "stream-tob", "stream-buffer", "easement", "open-space",
    "lot-boundary", "plat-line",
    "area-label", "road-label", "lot-label-num", "lot-label-acres",
}


def _infer_class(el: etree._Element, source_class: str | None, source_id: str | None) -> tuple[str | None, str | None]:
    """Best-effort guess at what runtime class + lot_id this shape should have.

    Hints, in order of preference:
      1. data-type attribute
      2. class attribute matching a known runtime class
      3. id starting with 'lot-' → ('lot', '<num>')
    """
    dtype = (el.get("data-type") or "").strip()
    if dtype:
        if dtype == "lot":
            data_lot = el.get("data-lot") or el.get("data-lot-id")
            if not data_lot and source_id and source_id.startswith("lot-"):
                data_lot = source_id[4:]
            return "lot", data_lot
        return dtype, None

    if source_class:
        for c in source_class.split():
            if c in KNOWN_RUNTIME_CLASSES:
                if c == "lot":
                    data_lot = el.get("data-lot") or el.get("data-lot-id")
                    if not data_lot and source_id and source_id.startswith("lot-"):
                        data_lot = source_id[4:]
                    return c, data_lot
                return c, None

    if source_id and source_id.startswith("lot-"):
        return "lot", source_id[4:]

    return None, None
