"""
End-to-end: PDF plat + DXF survey → {lot_id → polygon (in survey coords)}.

Algorithm per page:
  1. Polygonize the PDF page's stroked geometry.
  2. OCR the page for lot-number labels in PDF coordinates.
  3. Read the DXF lot-number labels (already in survey coordinates).
  4. For each OCR'd label, find a same-numbered DXF label whose position
     puts it inside one of the page's bbox region — that's our correspondence.
  5. Solve for the page's PDF→survey similarity transform.
  6. For each polygon, transform to survey coords, then test which DXF label
     it contains (point-in-polygon).
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import ezdxf
from shapely.geometry import Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.strtree import STRtree

from server.ingest.ocr import OcrLabel, ocr_page, filter_lot_numbers
from server.ingest.pdf import (
    DEFAULT_MIN_STROKE_WIDTH, DEFAULT_SNAP_RADIUS,
    PdfPage, extract_segments, polygonize_segments,
)
from server.ingest.registration import AffineTransform, fit_affine, fit_affine_ransac, residuals


# Areas smaller than this in PDF points² are slivers (intersection artefacts);
# anything bigger than this in survey ft² is the full subdivision outline.
LOT_MIN_PDF_AREA = 800
SUBDIVISION_OUTLINE_MIN_ACRES = 5.0       # any survey-space face larger than 5ac is presumed
                                          # to be the outer boundary, not a single lot
DXF_LOT_LABEL_LAYERS = ("C-PROP-LOTNUM", "C-PROP-LOTNUM-PHASE 1")
LOT_NUM_RE = re.compile(r"^\d{1,4}$")


@dataclass
class IngestedLot:
    lot_id: str               # canonical key (matches the lot number text)
    polygon_pdf: Polygon      # exterior ring in PDF point coords (Y down)
    polygon_survey: Polygon   # exterior ring in survey ft coords (Y up)
    page_num: int
    label_pdf: tuple[float, float]      # OCR'd label position
    label_survey: tuple[float, float]   # DXF label position


@dataclass
class PageReport:
    page_num: int
    n_segments: int
    n_polygons: int
    n_lot_polygons: int
    n_ocr_labels: int
    n_correspondences: int
    n_inliers: int                      # RANSAC inlier count
    transform_residual_ft: float        # mean residual on inliers
    transform: AffineTransform | None
    lots: list[IngestedLot] = field(default_factory=list)
    unmatched_polys: list[Polygon] = field(default_factory=list)
    unmatched_dxf_labels: list[tuple[str, float, float]] = field(default_factory=list)


@dataclass
class IngestResult:
    pages: list[PageReport]
    lots_by_id: dict[str, IngestedLot]
    dxf_label_total: int


def ingest_plat(
    pdf_path: Path,
    dxf_path: Path,
    *,
    min_stroke_width: float = DEFAULT_MIN_STROKE_WIDTH,
    snap_radius: float = DEFAULT_SNAP_RADIUS,
    page_nums: Iterable[int] | None = None,
    skip_first_page: bool = True,
    ocr_dpi: int = 300,
) -> IngestResult:
    """Run the full ingest. Returns one IngestResult covering all sheets."""
    dxf_labels = read_dxf_lot_labels(dxf_path)

    import fitz
    with fitz.open(str(pdf_path)) as doc:
        all_pages = list(range(len(doc)))
    if page_nums is None:
        page_nums = all_pages[1:] if skip_first_page else all_pages

    page_reports: list[PageReport] = []
    for pn in page_nums:
        rpt = _ingest_page(
            pdf_path=pdf_path,
            page_num=pn,
            dxf_labels=dxf_labels,
            min_stroke_width=min_stroke_width,
            snap_radius=snap_radius,
            ocr_dpi=ocr_dpi,
        )
        page_reports.append(rpt)

    lots_by_id: dict[str, IngestedLot] = {}
    for rpt in page_reports:
        for lot in rpt.lots:
            # If the same lot id appears on multiple sheets, keep the larger
            # polygon (sheets show overlap regions but the on-sheet lot is
            # always the larger drawing).
            existing = lots_by_id.get(lot.lot_id)
            if existing is None or lot.polygon_pdf.area > existing.polygon_pdf.area:
                lots_by_id[lot.lot_id] = lot

    return IngestResult(
        pages=page_reports,
        lots_by_id=lots_by_id,
        dxf_label_total=len(dxf_labels),
    )


# ──────────────────────────────────────────────────────────────────
# DXF label extraction
# ──────────────────────────────────────────────────────────────────

def read_dxf_lot_labels(dxf_path: Path) -> list[tuple[str, float, float]]:
    """Return [(lot_id, x_survey, y_survey), …] from the DXF lot-number layers."""
    doc = ezdxf.readfile(str(dxf_path))
    msp = doc.modelspace()
    out: list[tuple[str, float, float]] = []
    for e in msp:
        layer = e.dxf.layer if hasattr(e.dxf, "layer") else ""
        if layer not in DXF_LOT_LABEL_LAYERS:
            continue
        kind = e.dxftype()
        if kind == "MTEXT":
            txt = e.text or ""
        elif kind == "TEXT":
            txt = e.dxf.text or ""
        else:
            continue
        clean = _clean_mtext(txt)
        ins = e.dxf.insert
        out.append((clean, float(ins.x), float(ins.y)))
    return out


def _clean_mtext(txt: str) -> str:
    """Strip MTEXT formatting codes (\\f, \\P, {…}) leaving only the visible string."""
    txt = re.sub(r"\\[A-Za-z](?:[^;]*;)?", "", txt or "")
    return re.sub(r"[{}]", "", txt).strip()


# ──────────────────────────────────────────────────────────────────
# Per-page pipeline
# ──────────────────────────────────────────────────────────────────

def _ingest_page(
    pdf_path: Path,
    page_num: int,
    dxf_labels: list[tuple[str, float, float]],
    min_stroke_width: float,
    snap_radius: float,
    ocr_dpi: int,
) -> PageReport:
    page = extract_segments(pdf_path, page_num, min_stroke_width=min_stroke_width)
    polys_pdf = polygonize_segments(page.segments, snap_radius=snap_radius)
    lot_polys = [p for p in polys_pdf if p.area >= LOT_MIN_PDF_AREA]

    # OCR
    ocr_all = ocr_page(pdf_path, page_num, dpi=ocr_dpi)
    ocr_lots = filter_lot_numbers(ocr_all)

    # Build DXF index by lot id (numeric strings only — special tags handled separately)
    dxf_by_id: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for lid, x, y in dxf_labels:
        if LOT_NUM_RE.match(lid):
            dxf_by_id[lid].append((x, y))

    # Build correspondences. A given lot number may be OCR'd multiple times
    # on a page (the PDF often labels a lot at the centroid AND on a frontage
    # bearing line). Keep every (PDF→DXF) pair — RANSAC will pick the subset
    # that's consistent with a single transform; duplicates are noise it can
    # ignore.
    pdf_pts: list[tuple[float, float]] = []
    dxf_pts: list[tuple[float, float]] = []
    pairs_log: list[tuple[str, tuple[float, float], tuple[float, float]]] = []
    for lb in ocr_lots:
        if lb.text not in dxf_by_id:
            continue
        opts = dxf_by_id[lb.text]
        # If the DXF has multiple labels with the same number (rare; happens
        # when a single number is reused across phases), pair the OCR hit
        # with each candidate — RANSAC will discard the wrong ones.
        for x, y in opts:
            pdf_pts.append((lb.x, lb.y))
            dxf_pts.append((x, y))
            pairs_log.append((lb.text, (lb.x, lb.y), (x, y)))

    transform: AffineTransform | None = None
    residual_mean = float("inf")
    lots: list[IngestedLot] = []
    unmatched_polys: list[Polygon] = []
    on_page: list[tuple[str, float, float]] = []
    n_inliers = 0

    if len(pdf_pts) >= 3:
        # OCR correspondences are noisy: small dimension numbers may be
        # mis-tagged as lot numbers, "175" can appear twice on a sheet, etc.
        # RANSAC finds the largest subset that agrees on a single similarity
        # transform and ignores the rest.
        transform, inlier_mask = fit_affine_ransac(
            pdf_pts, dxf_pts,
            inlier_threshold=30.0,   # 30 ft — bigger than survey precision, smaller than the inter-lot gap
            iterations=300,
        )
        n_inliers = sum(inlier_mask)
        rs = residuals(transform, pdf_pts, dxf_pts)
        inlier_residuals = [r for r, ok in zip(rs, inlier_mask) if ok]
        residual_mean = (
            sum(inlier_residuals) / len(inlier_residuals)
            if inlier_residuals else float("inf")
        )

    if transform is not None:
        # Inverse for survey→PDF projection (closed-form so we don't refit
        # against potentially-noisy correspondences a second time).
        inv = transform.inverse()

        # Define the "this page" survey region as the bbox of the polygons
        # we extracted, transformed into survey space. Anything DXF-side
        # outside that bbox cannot belong to this page's polygons.
        survey_polys = [transform.transform_geom(p) for p in lot_polys]
        # Drop any polygon that came out absurdly large (page frame, full
        # subdivision outline that snuck in).
        ok_idx = [i for i, sp in enumerate(survey_polys)
                  if sp.area / 43560 <= SUBDIVISION_OUTLINE_MIN_ACRES]
        ok_polys_pdf = [lot_polys[i] for i in ok_idx]
        ok_polys_survey = [survey_polys[i] for i in ok_idx]

        # Survey bbox of valid polygons
        if ok_polys_survey:
            page_survey_minx = min(p.bounds[0] for p in ok_polys_survey)
            page_survey_miny = min(p.bounds[1] for p in ok_polys_survey)
            page_survey_maxx = max(p.bounds[2] for p in ok_polys_survey)
            page_survey_maxy = max(p.bounds[3] for p in ok_polys_survey)
            pad = 50.0  # ft of slack at sheet matchlines
            on_page = [
                (lid, sx, sy) for (lid, sx, sy) in dxf_labels
                if (page_survey_minx - pad <= sx <= page_survey_maxx + pad
                    and page_survey_miny - pad <= sy <= page_survey_maxy + pad)
            ]
        else:
            on_page = []

        # Forward match: for each in-bbox DXF label, find which (if any)
        # survey-polygon contains its position. Then resolve conflicts by
        # picking the label closest to the polygon centroid.
        if ok_polys_survey and on_page:
            tree = STRtree(ok_polys_survey)
            # poly_idx → list of (lid, sx, sy, dist_to_centroid)
            poly_candidates: dict[int, list[tuple[str, float, float, float]]] = {}
            for lid, sx, sy in on_page:
                pt = Point(sx, sy)
                for ci in tree.query(pt):
                    if ok_polys_survey[ci].contains(pt):
                        c = ok_polys_survey[ci].centroid
                        dist = ((c.x - sx) ** 2 + (c.y - sy) ** 2) ** 0.5
                        poly_candidates.setdefault(ci, []).append((lid, sx, sy, dist))
                        break

            taken_polys: set[int] = set()
            # Greedy: prefer matches closest to centroid first
            ranked = sorted(
                ((ci, cand) for ci, cands in poly_candidates.items() for cand in cands),
                key=lambda x: x[1][3],
            )
            taken_lots: set[str] = set()
            for ci, (lid, sx, sy, dist) in ranked:
                if ci in taken_polys or lid in taken_lots:
                    continue
                taken_polys.add(ci)
                taken_lots.add(lid)
                poly_pdf = ok_polys_pdf[ci]
                poly_survey = ok_polys_survey[ci]
                px, py = inv.apply(sx, sy)
                lots.append(IngestedLot(
                    lot_id=lid,
                    polygon_pdf=poly_pdf,
                    polygon_survey=poly_survey,
                    page_num=page_num,
                    label_pdf=(px, py),
                    label_survey=(sx, sy),
                ))
            for ci in range(len(ok_polys_pdf)):
                if ci not in taken_polys:
                    unmatched_polys.append(ok_polys_pdf[ci])

    # DXF labels expected on this page but not assigned to any polygon
    matched_ids = {lot.lot_id for lot in lots}
    unmatched_dxf = [(lid, sx, sy) for (lid, sx, sy) in on_page if lid not in matched_ids]

    return PageReport(
        page_num=page_num,
        n_segments=len(page.segments),
        n_polygons=len(polys_pdf),
        n_lot_polygons=len(lot_polys),
        n_ocr_labels=len(ocr_lots),
        n_correspondences=len(pdf_pts),
        n_inliers=n_inliers,
        transform_residual_ft=residual_mean,
        transform=transform,
        lots=lots,
        unmatched_polys=unmatched_polys,
        unmatched_dxf_labels=unmatched_dxf,
    )
