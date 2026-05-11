"""
Ingest pipeline: combine a recorded plat PDF and a survey DXF into a set of
lot polygons keyed by lot number, ready to drop into mapsmith.json.

The DXF carries lot-number text labels at trustworthy survey coordinates.
The PDF carries the *closed* lot geometry as vector paths. Neither alone is
enough — the DXF often lacks interior lot-to-lot boundaries (broken planar
graph) and the PDF text is rasterised as outlines (not extractable as text).

The pipeline:
  1. extract_polygons(pdf, page)   — polygonize stroked paths, width-filtered
  2. ocr_labels(pdf, page)          — Tesseract OCR for lot-number positions
  3. fit_transform(pdf_pts, dxf_pts) — least-squares affine fit
  4. match(polys, dxf_labels, transform) — assign lot id to each polygon
"""
from server.ingest.pdf import PdfPage, extract_segments, polygonize_segments
from server.ingest.ocr import OcrLabel, ocr_page
from server.ingest.registration import AffineTransform, fit_affine
from server.ingest.match import IngestedLot, IngestResult, ingest_plat
from server.ingest.to_project import apply_ingest_to_project

__all__ = [
    "PdfPage", "extract_segments", "polygonize_segments",
    "OcrLabel", "ocr_page",
    "AffineTransform", "fit_affine",
    "IngestedLot", "IngestResult", "ingest_plat",
    "apply_ingest_to_project",
]
