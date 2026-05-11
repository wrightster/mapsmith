"""
End-to-end CLI: turn a recorded plat PDF + survey DXF into a {lot_id → polygon} map.

Usage:
    python scripts/ingest-plat.py <pdf> <dxf> [--out lots.svg] [--report report.txt]

The output SVG is in survey coordinates (Y up) so it's easy to compare against
the existing tennyson-map.svg / preserve-west-map.svg.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server.ingest.match import IngestResult, ingest_plat  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf", type=Path, help="Plat PDF (closed lot polygons drawn as vector paths)")
    ap.add_argument("dxf", type=Path, help="Survey DXF (lot-number MTEXT in survey coords)")
    ap.add_argument("--out", type=Path, default=None, help="Write a preview SVG (survey coords)")
    ap.add_argument("--ocr-dpi", type=int, default=300)
    ap.add_argument("--min-stroke", type=float, default=0.9, help="Min PDF stroke width to keep")
    ap.add_argument("--snap", type=float, default=0.6, help="Endpoint snap radius (PDF points)")
    ap.add_argument("--include-first-page", action="store_true",
                    help="Also process page 0 (usually the title sheet — skipped by default)")
    args = ap.parse_args()

    print(f"Ingesting {args.pdf.name} + {args.dxf.name}...")
    result = ingest_plat(
        pdf_path=args.pdf,
        dxf_path=args.dxf,
        min_stroke_width=args.min_stroke,
        snap_radius=args.snap,
        ocr_dpi=args.ocr_dpi,
        skip_first_page=not args.include_first_page,
    )
    _print_report(result)
    if args.out:
        _write_svg(result, args.out)
        print(f"\nWrote preview SVG → {args.out}")
    return 0


def _print_report(r: IngestResult) -> None:
    print(f"\nDXF lot labels found: {r.dxf_label_total}")
    print(f"Pages processed: {len(r.pages)}\n")
    print(f"{'page':>5} {'segs':>6} {'polys':>6} {'lots':>5} {'ocr':>5} {'corr':>5} {'inlier':>7} {'resid_ft':>10} {'matched':>8}")
    for p in r.pages:
        rs = "—" if p.transform_residual_ft == float("inf") else f"{p.transform_residual_ft:.1f}"
        print(f"{p.page_num:>5} {p.n_segments:>6} {p.n_polygons:>6} {p.n_lot_polygons:>5} "
              f"{p.n_ocr_labels:>5} {p.n_correspondences:>5} {p.n_inliers:>7} {rs:>10} {len(p.lots):>8}")
    print()
    print(f"Total lots matched: {len(r.lots_by_id)} / {r.dxf_label_total}")
    if r.lots_by_id:
        ids = sorted(r.lots_by_id.keys(), key=lambda x: (len(x), x))
        head = ids[:8]; tail = ids[-8:]
        print(f"  ids: {head} … {tail}")
    # Unmatched per page
    any_unmatched = sum(len(p.unmatched_dxf_labels) for p in r.pages)
    if any_unmatched:
        print(f"\nDXF labels expected on a page but not assigned to a polygon: {any_unmatched}")
        for p in r.pages:
            if not p.unmatched_dxf_labels:
                continue
            preview = ", ".join(lid for lid, _, _ in p.unmatched_dxf_labels[:10])
            more = f" (+{len(p.unmatched_dxf_labels) - 10} more)" if len(p.unmatched_dxf_labels) > 10 else ""
            print(f"  page {p.page_num}: {preview}{more}")


def _write_svg(r: IngestResult, out_path: Path) -> None:
    if not r.lots_by_id:
        out_path.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
        return
    lots = list(r.lots_by_id.values())
    minx = min(l.polygon_survey.bounds[0] for l in lots)
    miny = min(l.polygon_survey.bounds[1] for l in lots)
    maxx = max(l.polygon_survey.bounds[2] for l in lots)
    maxy = max(l.polygon_survey.bounds[3] for l in lots)
    pad = max(maxx - minx, maxy - miny) * 0.02
    vb = (minx - pad, miny - pad, (maxx - minx) + 2 * pad, (maxy - miny) + 2 * pad)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb[0]:.2f} {vb[1]:.2f} {vb[2]:.2f} {vb[3]:.2f}">',
        # Survey Y grows up; SVG Y grows down. Flip via transform so rendered output is upright.
        f'<g transform="scale(1,-1) translate(0,{-(2 * miny + (maxy - miny)):.2f})">',
    ]
    for lot in lots:
        coords = " ".join(f"{x:.2f},{y:.2f}" for x, y in lot.polygon_survey.exterior.coords)
        parts.append(f'<polygon fill="#cfe6c0" fill-opacity="0.6" stroke="#2a4d1a" stroke-width="1.5" points="{coords}"/>')
        cx = lot.polygon_survey.centroid.x
        cy = lot.polygon_survey.centroid.y
        parts.append(
            f'<text x="{cx:.1f}" y="{cy:.1f}" font-size="14" text-anchor="middle" '
            f'transform="scale(1,-1) translate(0,{-2 * cy:.2f})" fill="#1a3010">{lot.lot_id}</text>'
        )
    parts.append("</g></svg>")
    out_path.write_text("\n".join(parts))


if __name__ == "__main__":
    sys.exit(main())
