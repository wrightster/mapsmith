"""
Interactive shape builder: turn a network of line-like Shapes into closed faces
the user can click to assemble into a lot polygon.

Two operations, mirroring how Illustrator's Shape Builder works:

  polygonize(shape_ids, bbox?, extend_tolerance, snap_tolerance)
      → faces (closed polygons), node coordinates (where lines cross),
        + stats on what was extended.

  union(polygons)
      → a single Polygon (or MultiPolygon if the selection has gaps).

Both are stateless. The client renders the returned faces, lets the user
toggle them, then sends the chosen face rings back for the union step.

Reuses the same snap+polygonize core as `pdf.py`. The new piece here is
*bounded* line extension: for every free endpoint we cast a short ray along
the line's own direction and stop at the first other line we'd hit (within
`extend_tolerance`). This closes "near miss" intersections without making
unrelated lines reach across the map.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable

from shapely.geometry import LineString, MultiLineString, Point, Polygon
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree


# ──────────────────────────────────────────────────────────────────
# Data shapes
# ──────────────────────────────────────────────────────────────────

@dataclass
class Face:
    """One polygonized face: the polygon ring + simple summary stats."""
    index: int
    polygon: Polygon
    area: float
    centroid: tuple[float, float]


@dataclass
class PolygonizeStats:
    input_segments: int
    extended_segments: int
    noded_segments: int   # after unary_union
    faces: int
    nodes: int


# ──────────────────────────────────────────────────────────────────
# Extract LineStrings from Shape dicts
# ──────────────────────────────────────────────────────────────────

# Shapes whose geometry contributes line work to polygonize. Polygons
# (`lot`, `open-space`) contribute their outer ring so adjacent draws snap
# to existing lot edges. Pure label/marker types are ignored.
LINE_TYPES = {"polyline", "polygon", "line", "path"}


def shape_to_linestrings(shape: dict[str, Any]) -> list[LineString]:
    """Pull all LineStrings out of a Shape's geometry. Best-effort: SVG path
    `d` strings only handle M/L (and uppercase variants), beziers are skipped
    in v1 (most DXF-imported geometry is polyline anyway)."""
    typ = shape.get("type")
    if typ not in LINE_TYPES:
        return []
    g = shape.get("geometry") or {}
    out: list[LineString] = []

    if typ in ("polyline", "polygon"):
        pts = _parse_points(g.get("points"))
        if len(pts) >= 2:
            # Polygons: close the ring if it isn't already
            if typ == "polygon" and pts[0] != pts[-1]:
                pts = [*pts, pts[0]]
            for i in range(len(pts) - 1):
                if pts[i] != pts[i + 1]:
                    out.append(LineString([pts[i], pts[i + 1]]))

    elif typ == "line":
        try:
            x1, y1 = float(g["x1"]), float(g["y1"])
            x2, y2 = float(g["x2"]), float(g["y2"])
        except (KeyError, ValueError, TypeError):
            return []
        if (x1, y1) != (x2, y2):
            out.append(LineString([(x1, y1), (x2, y2)]))

    elif typ == "path":
        out.extend(_path_d_to_segments(g.get("d") or ""))

    return out


def _parse_points(s: Any) -> list[tuple[float, float]]:
    """SVG points string → list of (x, y). Accepts comma- or space-separated."""
    if not isinstance(s, str):
        return []
    nums: list[float] = []
    for tok in s.replace(",", " ").split():
        try:
            nums.append(float(tok))
        except ValueError:
            return []
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]


def _path_d_to_segments(d: str) -> list[LineString]:
    """Minimal SVG path flattener: M/L/Z (and lowercase). Curves are skipped.

    This covers the path-shaped polygons our DXF importer emits and any
    hand-edited straight-line paths. Bezier/arc support can land later if
    we start polygonizing curved imports."""
    out: list[LineString] = []
    if not d:
        return out
    tokens = _path_tokenize(d)
    cur = (0.0, 0.0)
    start = (0.0, 0.0)
    i = 0
    while i < len(tokens):
        cmd = tokens[i]
        if not isinstance(cmd, str):
            i += 1
            continue
        i += 1
        if cmd in ("M", "m"):
            # First pair = moveto; subsequent pairs = implicit lineto
            if i + 1 >= len(tokens):
                break
            x, y = float(tokens[i]), float(tokens[i + 1])
            i += 2
            if cmd == "m":
                x += cur[0]; y += cur[1]
            cur = (x, y)
            start = cur
            while i + 1 < len(tokens) and not isinstance(tokens[i], str):
                nx, ny = float(tokens[i]), float(tokens[i + 1])
                i += 2
                if cmd == "m":
                    nx += cur[0]; ny += cur[1]
                if (nx, ny) != cur:
                    out.append(LineString([cur, (nx, ny)]))
                cur = (nx, ny)
        elif cmd in ("L", "l"):
            while i + 1 < len(tokens) and not isinstance(tokens[i], str):
                nx, ny = float(tokens[i]), float(tokens[i + 1])
                i += 2
                if cmd == "l":
                    nx += cur[0]; ny += cur[1]
                if (nx, ny) != cur:
                    out.append(LineString([cur, (nx, ny)]))
                cur = (nx, ny)
        elif cmd in ("H", "h"):
            while i < len(tokens) and not isinstance(tokens[i], str):
                nx = float(tokens[i]); i += 1
                if cmd == "h":
                    nx += cur[0]
                ny = cur[1]
                if (nx, ny) != cur:
                    out.append(LineString([cur, (nx, ny)]))
                cur = (nx, ny)
        elif cmd in ("V", "v"):
            while i < len(tokens) and not isinstance(tokens[i], str):
                ny = float(tokens[i]); i += 1
                if cmd == "v":
                    ny += cur[1]
                nx = cur[0]
                if (nx, ny) != cur:
                    out.append(LineString([cur, (nx, ny)]))
                cur = (nx, ny)
        elif cmd in ("Z", "z"):
            if cur != start:
                out.append(LineString([cur, start]))
            cur = start
        else:
            # Unsupported (C, Q, A, S, T) — skip its operands until next cmd
            while i < len(tokens) and not isinstance(tokens[i], str):
                i += 1
    return out


def _path_tokenize(d: str) -> list[Any]:
    """Split an SVG path `d` into letters and numbers, in order."""
    tokens: list[Any] = []
    i = 0
    n = len(d)
    while i < n:
        c = d[i]
        if c.isalpha():
            tokens.append(c)
            i += 1
        elif c in " ,\t\n\r":
            i += 1
        else:
            # Number: -? digits . digits e±digits
            j = i
            if d[j] in "+-":
                j += 1
            while j < n and (d[j].isdigit() or d[j] == "."):
                j += 1
            if j < n and d[j] in "eE":
                j += 1
                if j < n and d[j] in "+-":
                    j += 1
                while j < n and d[j].isdigit():
                    j += 1
            if j == i:
                # Unparseable; skip a char to avoid infinite loop
                i += 1
                continue
            try:
                tokens.append(float(d[i:j]))
            except ValueError:
                pass
            i = j
    return tokens


# ──────────────────────────────────────────────────────────────────
# Bounded line extension
# ──────────────────────────────────────────────────────────────────

def bounded_extend(
    segs: list[LineString],
    tolerance: float,
) -> tuple[list[LineString], int]:
    """Extend every free endpoint along its line's own direction, stopping at
    the first other segment we'd hit within `tolerance` units.

    A "free" endpoint is one that has no other segment endpoint within
    `tolerance` (so it isn't already connected). The extension is bounded:
    we cast a ray of length `tolerance` and take the closest intersection
    within that window. No intersection → no extension.

    Returns (segments + extensions, count_extended).
    """
    if tolerance <= 0 or not segs:
        return list(segs), 0

    # Index every segment endpoint; an endpoint is "free" if no *other*
    # endpoint sits within tolerance of it.
    endpoints: list[tuple[int, int, float, float]] = []  # (seg_idx, end_idx, x, y)
    for si, seg in enumerate(segs):
        coords = list(seg.coords)
        endpoints.append((si, 0, coords[0][0], coords[0][1]))
        endpoints.append((si, 1, coords[-1][0], coords[-1][1]))

    pt_geoms = [Point(e[2], e[3]) for e in endpoints]
    pt_tree = STRtree(pt_geoms)
    seg_tree = STRtree(segs)

    tol2 = tolerance * tolerance
    extensions: list[LineString] = []

    for k, (seg_idx, end_idx, x, y) in enumerate(endpoints):
        # Free check: any other endpoint within tolerance? (Skip self.)
        is_free = True
        for ci in pt_tree.query(pt_geoms[k].buffer(tolerance)):
            if ci == k:
                continue
            ox, oy = endpoints[ci][2], endpoints[ci][3]
            if (ox - x) ** 2 + (oy - y) ** 2 < tol2:
                is_free = False
                break
        if not is_free:
            continue

        # Outward direction at this endpoint
        seg = segs[seg_idx]
        coords = list(seg.coords)
        if end_idx == 0:
            inner = coords[1]
            outer = coords[0]
        else:
            inner = coords[-2]
            outer = coords[-1]
        dx = outer[0] - inner[0]
        dy = outer[1] - inner[1]
        norm = math.hypot(dx, dy)
        if norm == 0:
            continue
        ux, uy = dx / norm, dy / norm
        target = (outer[0] + ux * tolerance, outer[1] + uy * tolerance)
        ray = LineString([outer, target])

        # Nearest hit against other segments
        best_d2 = tol2 + 1
        best_pt: tuple[float, float] | None = None
        for ci in seg_tree.query(ray):
            if ci == seg_idx:
                continue
            other = segs[ci]
            inter = ray.intersection(other)
            if inter.is_empty:
                continue
            candidates: list[tuple[float, float]] = []
            gt = inter.geom_type
            if gt == "Point":
                candidates.append((inter.x, inter.y))
            elif gt == "MultiPoint":
                candidates.extend((p.x, p.y) for p in inter.geoms)
            elif gt == "LineString":
                # Collinear overlap — take both endpoints; closest wins.
                lc = list(inter.coords)
                candidates.extend([(lc[0][0], lc[0][1]), (lc[-1][0], lc[-1][1])])
            elif gt == "GeometryCollection":
                for g in inter.geoms:
                    if g.geom_type == "Point":
                        candidates.append((g.x, g.y))
            for (px, py) in candidates:
                d2 = (px - outer[0]) ** 2 + (py - outer[1]) ** 2
                # Don't extend "backwards" — skip points at the source endpoint
                if d2 < 1e-9:
                    continue
                if d2 < best_d2:
                    best_d2 = d2
                    best_pt = (px, py)

        if best_pt is not None:
            extensions.append(LineString([outer, best_pt]))

    return segs + extensions, len(extensions)


# ──────────────────────────────────────────────────────────────────
# Main entry: polygonize a set of shapes
# ──────────────────────────────────────────────────────────────────

def polygonize_shapes(
    shapes: Iterable[dict[str, Any]],
    bbox: tuple[float, float, float, float] | None = None,
    extend_tolerance: float = 0.0,
    snap_tolerance: float = 0.0,
) -> tuple[list[Face], list[tuple[float, float]], PolygonizeStats]:
    """Polygonize the line work from a collection of Shapes.

    Args:
        shapes:           Shape dicts (project.shapes elements). Only
                          line-like types contribute geometry.
        bbox:             (x, y, w, h) — if provided, segments are clipped to
                          this box before polygonizing. Used to scope the
                          operation to the area around a pending-lot marker.
        extend_tolerance: bounded line-extension radius. 0 = disabled.
        snap_tolerance:   endpoint snap radius (same as the PDF pipeline).

    Returns (faces, node_points, stats). Faces sorted small-to-large by area
    so tiny interior faces render on top of huge enclosing ones.
    """
    # Step 1: shapes → flat list of LineStrings
    segs: list[LineString] = []
    for s in shapes:
        if not s.get("enabled", True):
            continue
        segs.extend(shape_to_linestrings(s))

    input_count = len(segs)
    if input_count == 0:
        return [], [], PolygonizeStats(0, 0, 0, 0, 0)

    # Step 2: clip to bbox if requested
    if bbox is not None:
        x, y, w, h = bbox
        box = Polygon([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
        clipped: list[LineString] = []
        for seg in segs:
            inter = seg.intersection(box)
            if inter.is_empty:
                continue
            if inter.geom_type == "LineString":
                if inter.length > 0:
                    clipped.append(inter)
            elif inter.geom_type == "MultiLineString":
                for g in inter.geoms:
                    if g.length > 0:
                        clipped.append(g)
            # Points (line just touches box corner) — ignore
        segs = clipped

    # Step 3: bounded extension
    segs, extended_count = bounded_extend(segs, extend_tolerance)

    # Step 4: snap endpoints (reuse the PDF pipeline's helper). We can't
    # import it because of circular module concerns at startup time, so
    # inline a compact version here.
    if snap_tolerance > 0:
        segs = _snap_endpoints(segs, snap_tolerance)

    # Step 5: union (nodes all crossings) + polygonize
    if not segs:
        return [], [], PolygonizeStats(input_count, extended_count, 0, 0, 0)
    merged = unary_union(MultiLineString(segs))
    noded_count = (
        len(merged.geoms) if merged.geom_type == "MultiLineString"
        else (1 if merged.geom_type == "LineString" else 0)
    )
    polys = list(polygonize(merged))

    # Step 6: build Face objects
    faces: list[Face] = []
    for i, poly in enumerate(sorted(polys, key=lambda p: p.area)):
        c = poly.centroid
        faces.append(Face(index=i, polygon=poly, area=poly.area, centroid=(c.x, c.y)))

    # Step 7: node coordinates (where ≥3 segments meet, plus all unique vertices
    # in the noded graph). We just take every unique vertex of the noded line
    # work — cheap and visually useful as snap targets.
    node_set: set[tuple[float, float]] = set()
    geoms = merged.geoms if merged.geom_type == "MultiLineString" else [merged]
    for g in geoms:
        for x, y in g.coords:
            node_set.add((round(x, 6), round(y, 6)))
    nodes = sorted(node_set)

    stats = PolygonizeStats(
        input_segments=input_count,
        extended_segments=extended_count,
        noded_segments=noded_count,
        faces=len(faces),
        nodes=len(nodes),
    )
    return faces, nodes, stats


def _snap_endpoints(segs: list[LineString], radius: float) -> list[LineString]:
    """Snap endpoints that are within `radius` of each other to a shared
    representative coordinate.

    The coarse pre-dedup (round-to-grid) keeps this near-linear, but it can
    split near-duplicate endpoints across bucket boundaries when they
    straddle a grid line. A union-find pass over the canonical seeds (within
    `radius` of each other → merged) repairs that."""
    if not segs or radius <= 0:
        return list(segs)
    radius2 = radius * radius

    coarse: dict[tuple[int, int], tuple[float, float]] = {}
    for seg in segs:
        for x, y in (seg.coords[0], seg.coords[-1]):
            key = (round(x / radius), round(y / radius))
            coarse.setdefault(key, (float(x), float(y)))
    canonical = list(coarse.values())

    pts = [Point(x, y) for x, y in canonical]
    tree = STRtree(pts)

    # Union-find: merge canonical points that are within `radius` of each other.
    parent = list(range(len(canonical)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    for i, p in enumerate(pts):
        for j in tree.query(p.buffer(radius)):
            if j <= i:
                continue
            cx, cy = canonical[j]
            if (cx - canonical[i][0]) ** 2 + (cy - canonical[i][1]) ** 2 < radius2:
                union(i, j)

    rep_of: dict[int, tuple[float, float]] = {}
    for i in range(len(canonical)):
        r = find(i)
        if r not in rep_of:
            rep_of[r] = canonical[i]

    def snap_one(x: float, y: float) -> tuple[float, float]:
        best_idx, best_d = -1, radius2 + 1
        for ci in tree.query(Point(x, y).buffer(radius)):
            cx, cy = canonical[ci]
            d = (cx - x) ** 2 + (cy - y) ** 2
            if d < best_d:
                best_d = d
                best_idx = ci
        if best_idx < 0:
            return (float(x), float(y))
        return rep_of[find(best_idx)]

    out: list[LineString] = []
    for seg in segs:
        new = [snap_one(x, y) for x, y in seg.coords]
        if new[0] == new[-1]:
            continue
        out.append(LineString(new))
    return out


# ──────────────────────────────────────────────────────────────────
# Union of selected faces
# ──────────────────────────────────────────────────────────────────

def union_polygons(rings: list[list[tuple[float, float]]]) -> Polygon | Any:
    """Union a list of polygon rings into one geometry. Returns Shapely
    Polygon or MultiPolygon. Raises ValueError on empty input."""
    if not rings:
        raise ValueError("no polygons to union")
    polys = [Polygon(r) for r in rings if len(r) >= 3]
    if not polys:
        raise ValueError("no valid polygons (need ≥3 vertices each)")
    return unary_union(polys)
