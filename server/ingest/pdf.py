"""
PDF page → vector segments → closed polygons.

Width-filters stroked paths to drop text outlines (filled, no stroke) and the
0.72-pt cosmetic strokes used for hatching, dimensions and contours. The
heavier strokes (≥0.9 pt by default) carry property lines, road edges and
boundary arcs.

Snapping uses an R-tree-based proximity merge instead of a fixed grid so
sub-point precision differences between adjacent flattened beziers and their
straight neighbours fuse into a single noded vertex.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import fitz
from shapely.geometry import LineString, MultiLineString, Polygon
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

# Defaults tuned on the Preserve West plat (PDF rendered at 1728×1296 pt).
# Lighter strokes (0.72 pt) carry text outlines and hatching; lot/road/property
# linework starts at 0.96 pt.
DEFAULT_MIN_STROKE_WIDTH = 0.9
DEFAULT_SNAP_RADIUS = 0.6     # PDF points; tightened from the prototype's 0.5
DEFAULT_BEZIER_STEPS = 12     # cubic flattening; cul-de-sac arcs need ≥10 to node cleanly


@dataclass
class PdfPage:
    """A page of the source plat with its extracted line segments."""
    pdf_path: Path
    page_num: int
    rect: tuple[float, float, float, float]  # (x0, y0, x1, y1) in PDF points
    segments: list[LineString]


def extract_segments(
    pdf_path: Path,
    page_num: int,
    min_stroke_width: float = DEFAULT_MIN_STROKE_WIDTH,
    bezier_steps: int = DEFAULT_BEZIER_STEPS,
) -> PdfPage:
    """Pull width-filtered stroked line segments from a single PDF page."""
    doc = fitz.open(str(pdf_path))
    try:
        page = doc[page_num]
        segs: list[LineString] = []
        for d in page.get_drawings():
            if d.get("type") not in ("s", "fs"):  # must have a stroke component
                continue
            w = d.get("width", 0) or 0
            if w < min_stroke_width:
                continue
            for it in d["items"]:
                kind = it[0]
                if kind == "l":
                    p1, p2 = it[1], it[2]
                    if (p1.x, p1.y) != (p2.x, p2.y):
                        segs.append(LineString([(p1.x, p1.y), (p2.x, p2.y)]))
                elif kind == "c":
                    segs.extend(_flatten_bezier(it[1], it[2], it[3], it[4], bezier_steps))
                elif kind == "qu":
                    # PyMuPDF "qu" is a Quad (4-corner ornament, e.g. arrowheads
                    # and dimension ticks), not a quadratic Bézier. The corners
                    # come as ul, ur, ll, lr; we walk them as a closed quad so
                    # any large quad (rare) still nodes into the polygonize.
                    quad = it[1]
                    ul, ur, ll, lr = quad.ul, quad.ur, quad.ll, quad.lr
                    pts = [(ul.x, ul.y), (ur.x, ur.y), (lr.x, lr.y), (ll.x, ll.y), (ul.x, ul.y)]
                    for i in range(4):
                        if pts[i] != pts[i + 1]:
                            segs.append(LineString([pts[i], pts[i + 1]]))
                elif kind == "re":
                    r = it[1]
                    pts = [
                        (r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1), (r.x0, r.y0),
                    ]
                    for i in range(4):
                        if pts[i] != pts[i + 1]:
                            segs.append(LineString([pts[i], pts[i + 1]]))
        return PdfPage(
            pdf_path=Path(pdf_path),
            page_num=page_num,
            rect=(page.rect.x0, page.rect.y0, page.rect.x1, page.rect.y1),
            segments=segs,
        )
    finally:
        doc.close()


def polygonize_segments(
    segments: list[LineString],
    snap_radius: float = DEFAULT_SNAP_RADIUS,
) -> list[Polygon]:
    """Snap, node and polygonize a flat list of line segments."""
    if not segments:
        return []
    snapped = _snap_endpoints(segments, snap_radius)
    if not snapped:
        return []
    merged = unary_union(MultiLineString(snapped))
    return list(polygonize(merged))


# ──────────────────────────────────────────────────────────────────
# Internals
# ──────────────────────────────────────────────────────────────────

def _flatten_bezier(p1, p2, p3, p4, steps: int) -> list[LineString]:
    """Flatten a cubic Bézier into `steps` straight segments."""
    out = []
    prev = (p1.x, p1.y)
    for i in range(1, steps + 1):
        t = i / steps
        u = 1 - t
        x = u**3 * p1.x + 3 * u**2 * t * p2.x + 3 * u * t**2 * p3.x + t**3 * p4.x
        y = u**3 * p1.y + 3 * u**2 * t * p2.y + 3 * u * t**2 * p3.y + t**3 * p4.y
        nxt = (x, y)
        if prev != nxt:
            out.append(LineString([prev, nxt]))
        prev = nxt
    return out


def _snap_endpoints(segs: list[LineString], radius: float) -> list[LineString]:
    """Cluster nearby endpoints with an R-tree so sub-radius gaps fuse.

    Bezier-flattened curves have endpoints that are within sub-pixel precision
    of adjacent straight strokes but rarely identical. A grid snap collapses
    those — but only if the snapping line happens to fall between buckets.
    The R-tree variant pulls every endpoint within `radius` of a canonical
    seed onto the same coordinate, regardless of grid alignment.
    """
    if not segs:
        return []
    if radius <= 0:
        return list(segs)

    # Collect unique endpoints (rough grid pre-pass to avoid O(n²) clustering)
    coarse: dict[tuple[int, int], tuple[float, float]] = {}
    for seg in segs:
        for x, y in (seg.coords[0], seg.coords[-1]):
            key = (round(x / radius), round(y / radius))
            coarse.setdefault(key, (float(x), float(y)))
    canonical = list(coarse.values())

    # R-tree on canonical points; for each segment endpoint, snap to the
    # nearest canonical point within `radius`. Falls back to the coarse seed.
    from shapely.geometry import Point
    pts = [Point(x, y) for x, y in canonical]
    tree = STRtree(pts)

    def snap_one(x: float, y: float) -> tuple[float, float]:
        candidates = tree.query(Point(x, y).buffer(radius))
        best = None
        best_d = radius * radius + 1
        for ci in candidates:
            cx, cy = canonical[ci]
            d = (cx - x) ** 2 + (cy - y) ** 2
            if d < best_d:
                best_d = d
                best = (cx, cy)
        if best is not None:
            return best
        return (float(x), float(y))

    out: list[LineString] = []
    for seg in segs:
        new = [snap_one(x, y) for x, y in seg.coords]
        if new[0] == new[-1]:
            continue
        out.append(LineString(new))
    return out
