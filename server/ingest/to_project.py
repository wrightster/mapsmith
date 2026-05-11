"""
Glue between the ingest pipeline (IngestResult) and the canonical Project state.

Two-direction translation:
  - matched lots → Shape (polygon) + Lot rows
  - unmatched DXF labels → PendingLot markers

Coordinates: the ingest pipeline emits polygons in DXF *survey* space, where Y
grows up. SVG geometry expects Y down. We Y-flip once here so everything in
the project file is already in render-ready coordinates.
"""
from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

from shapely.geometry import Polygon

from server.ingest.match import IngestResult
from server.schema.mapsmith_schema import (
    Lot,
    PendingLot,
    Project,
    Shape,
    ViewBox,
)

VIEWBOX_PAD_FRACTION = 0.04
LOT_NUM_RE = re.compile(r"^\d{1,4}$")


def apply_ingest_to_project(
    project: Project,
    result: IngestResult,
    *,
    replace_existing_lots: bool = True,
) -> dict[str, int]:
    """Mutate `project` in place with the matched-lot shapes and pending markers.

    Returns a summary dict for the caller to surface.

    `replace_existing_lots=True` clears prior plat-ingest output but PRESERVES
    user-drawn polygons (source_layer='manual-draw'). The corresponding Lot
    record and any pending marker are also kept for those.
    """
    if replace_existing_lots:
        preserved_ids: set[str] = {
            s.lot_id for s in project.shapes
            if s.source_layer == "manual-draw" and s.lot_id
        }
        project.shapes = [
            s for s in project.shapes
            if s.source_layer == "manual-draw"
            or not (s.id.startswith("lot-") and (s.cls == "lot" or s.cls is None))
        ]
        project.lots = [l for l in project.lots if l.lot_id in preserved_ids]
        project.pending_lots = []

    n_shapes_before = len(project.shapes)
    n_lots_before = len(project.lots)

    # Matched lots → Shape + Lot. Skip lots the user has already drawn manually
    # so we don't clobber their work.
    manual_lot_ids = {
        s.lot_id for s in project.shapes
        if s.source_layer == "manual-draw" and s.lot_id
    }
    for lot_id, ingested in result.lots_by_id.items():
        if lot_id in manual_lot_ids:
            continue
        sid = _shape_id_for(lot_id)
        points = _polygon_to_svg_points(ingested.polygon_survey)
        project.shapes.append(Shape(
            id=sid,
            type="polygon",
            geometry={"points": points},
            cls="lot",
            lot_id=lot_id,
            source_layer="plat-ingest",
        ))
        # Add Lot record unless one already exists for this id
        if not any(l.lot_id == lot_id for l in project.lots):
            project.lots.append(Lot(
                lot_id=lot_id,
                lot_number=lot_id if LOT_NUM_RE.match(lot_id) else "",
                acres=f"{ingested.polygon_survey.area / 43560:.3f}",
                status="available",
            ))

    # Unmatched DXF labels → PendingLot, except for lots the user has already
    # closed manually (their polygon is the source of truth now).
    matched_ids = set(result.lots_by_id.keys()) | manual_lot_ids
    seen_pending: set[str] = set()
    for page in result.pages:
        for lid, sx, sy in page.unmatched_dxf_labels:
            if lid in matched_ids or lid in seen_pending:
                continue
            seen_pending.add(lid)
            project.pending_lots.append(PendingLot(
                lot_id=lid,
                x=float(sx),
                y=float(-sy),   # match shape Y-flip
                source=f"plat-ingest p{page.page_num}",
                note=f"OCR matched {page.n_correspondences} labels on this page "
                     f"(residual {page.transform_residual_ft:.1f} ft); "
                     "this lot's polygon wasn't closed by the polygonizer.",
            ))

    # Recompute viewBox from all shapes + pending markers
    project.viewBox = _compute_viewbox(project)

    return {
        "matched_lots": len(result.lots_by_id),
        "pending_lots": len(project.pending_lots),
        "shapes_added": len(project.shapes) - n_shapes_before,
        "lots_added": len(project.lots) - n_lots_before,
    }


# ──────────────────────────────────────────────────────────────────
# Internals
# ──────────────────────────────────────────────────────────────────

def _shape_id_for(lot_id: str) -> str:
    """Stable, slug-safe shape id derived from a lot id."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", lot_id)
    return f"lot-{safe}"


def _polygon_to_svg_points(poly: Polygon) -> str:
    """Serialize a shapely polygon exterior to an SVG `points` string with Y flipped."""
    return " ".join(f"{x:.3f},{-y:.3f}" for x, y in poly.exterior.coords)


def _compute_viewbox(project: Project) -> ViewBox:
    """Fit a viewBox around all shapes + pending lots, padded slightly."""
    xs: list[float] = []
    ys: list[float] = []
    for s in project.shapes:
        if s.type == "polygon":
            pts = _parse_points(s.geometry.get("points", ""))
            xs.extend(p[0] for p in pts)
            ys.extend(p[1] for p in pts)
    for p in project.pending_lots:
        xs.append(p.x)
        ys.append(p.y)
    if not xs:
        return ViewBox()
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    pad = max(maxx - minx, maxy - miny) * VIEWBOX_PAD_FRACTION
    return ViewBox(
        x=minx - pad,
        y=miny - pad,
        w=(maxx - minx) + 2 * pad,
        h=(maxy - miny) + 2 * pad,
        padding=0.0,
    )


def _parse_points(s: str) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for tok in s.split():
        if "," not in tok:
            continue
        x, y = tok.split(",", 1)
        try:
            out.append((float(x), float(y)))
        except ValueError:
            continue
    return out
