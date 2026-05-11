"""
Prototype: turn disconnected CAD line work into closed lot polygons.

Pulls LINE / ARC / LWPOLYLINE entities off a chosen DXF layer, snaps
near-coincident endpoints together, nodes the network at intersections,
and runs shapely.ops.polygonize to extract closed faces.

Usage:
    python scripts/polygonize_dxf.py <path-to-dxf> [--layer V-PROP] [--snap 0.05] [--out lots.svg]

This is a throwaway investigation script, not part of the server pipeline.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import ezdxf
from ezdxf import path as ezpath
from shapely.geometry import LineString, MultiLineString, Polygon
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree


def extract_segments(dxf_path: Path, layers: list[str], tess: float) -> list[LineString]:
    doc = ezdxf.readfile(str(dxf_path))
    msp = doc.modelspace()
    segs: list[LineString] = []
    layer_set = set(layers)
    for e in msp:
        if (e.dxf.layer if hasattr(e.dxf, "layer") else "") not in layer_set:
            continue
        kind = e.dxftype()
        if kind == "LINE":
            s, t = e.dxf.start, e.dxf.end
            segs.append(LineString([(float(s.x), float(s.y)), (float(t.x), float(t.y))]))
        elif kind in ("LWPOLYLINE", "POLYLINE", "ARC", "SPLINE", "ELLIPSE"):
            try:
                pts = [(v.x, v.y) for v in ezpath.make_path(e).flattening(distance=tess)]
            except Exception:
                continue
            if len(pts) < 2:
                continue
            for i in range(len(pts) - 1):
                segs.append(LineString([pts[i], pts[i + 1]]))
    return segs


def snap_endpoints(segs: list[LineString], tol: float) -> list[LineString]:
    """Bucket all endpoints onto a tol-sized grid and rewrite segments to use the
    canonical bucket coordinate. Cheap, deterministic alternative to a full
    R-tree snap; works well on clean CAD where gaps are sub-millimetre."""
    if tol <= 0:
        return segs

    def key(p):
        return (round(p[0] / tol), round(p[1] / tol))

    bucket: dict[tuple[int, int], tuple[float, float]] = {}
    for seg in segs:
        for p in seg.coords:
            k = key(p)
            bucket.setdefault(k, (float(p[0]), float(p[1])))

    out: list[LineString] = []
    for seg in segs:
        new = [bucket[key(p)] for p in seg.coords]
        if new[0] == new[-1] and len(new) == 2:
            continue  # collapsed to a point
        out.append(LineString(new))
    return out


def polygonize_network(segs: list[LineString]) -> list[Polygon]:
    """Node the network (unary_union splits at every crossing) and polygonize."""
    if not segs:
        return []
    merged = unary_union(MultiLineString(segs))
    return list(polygonize(merged))


def report(segs_in, segs_snapped, polys, layer):
    print(f"Layer:                {layer}")
    print(f"Raw segments:         {len(segs_in)}")
    print(f"Segments after snap:  {len(segs_snapped)}")
    print(f"Closed faces:         {len(polys)}")
    if polys:
        areas = sorted(p.area for p in polys)
        print(f"Area  min / med / max: {areas[0]:.2f} / {areas[len(areas)//2]:.2f} / {areas[-1]:.2f}")
        # Histogram-ish dump so we can spot sliver faces from non-noded crossings.
        print("Area distribution:")
        for p in sorted(polys, key=lambda p: p.area, reverse=True):
            print(f"  area={p.area:12.2f}   centroid=({p.centroid.x:.1f},{p.centroid.y:.1f})")


def write_svg(polys: list[Polygon], out_path: Path) -> None:
    """Quick eyeball SVG so we can see whether the faces look like real lots."""
    if not polys:
        out_path.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
        return
    minx = min(p.bounds[0] for p in polys)
    miny = min(p.bounds[1] for p in polys)
    maxx = max(p.bounds[2] for p in polys)
    maxy = max(p.bounds[3] for p in polys)
    pad = max(maxx - minx, maxy - miny) * 0.02
    vb = (minx - pad, miny - pad, (maxx - minx) + 2 * pad, (maxy - miny) + 2 * pad)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb[0]:.2f} {vb[1]:.2f} {vb[2]:.2f} {vb[3]:.2f}">',
        '<g transform="scale(1,-1) translate(0,' + f'{-(2*miny + (maxy-miny)):.2f}' + ')" '
        'fill="#cfe6c0" fill-opacity="0.5" stroke="#2a4d1a" stroke-width="0.5">',
    ]
    for p in polys:
        coords = " ".join(f"{x:.2f},{y:.2f}" for x, y in p.exterior.coords)
        parts.append(f'<polygon points="{coords}"/>')
    parts.append("</g></svg>")
    out_path.write_text("\n".join(parts))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dxf", type=Path)
    ap.add_argument("--layer", action="append", default=None,
                    help="DXF layer to include (repeat for multiple); default: V-PROP V-RWAY")
    ap.add_argument("--snap", type=float, default=0.05,
                    help="endpoint snap tolerance in DXF units")
    ap.add_argument("--tess", type=float, default=0.25,
                    help="arc tessellation chord length")
    ap.add_argument("--min-area", type=float, default=0.0,
                    help="discard faces below this area (filter slivers)")
    ap.add_argument("--out", type=Path, default=None,
                    help="optional path to write a preview SVG")
    args = ap.parse_args()

    layers = args.layer or ["V-PROP", "V-RWAY"]
    segs = extract_segments(args.dxf, layers, args.tess)
    snapped = snap_endpoints(segs, args.snap)
    polys = polygonize_network(snapped)
    if args.min_area > 0:
        polys = [p for p in polys if p.area >= args.min_area]

    report(segs, snapped, polys, ", ".join(layers))
    if args.out:
        write_svg(polys, args.out)
        print(f"Wrote preview SVG → {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
