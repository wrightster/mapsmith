"""
OCR a PDF page to find lot-number label positions.

Plat PDFs from civil CAD usually rasterise text as path outlines, so the
literal text spans are unrecoverable from the PDF stream. We render the page
to a high-DPI raster and run Tesseract over it. Tesseract's word boxes give
us a label string and a center point in PDF-page coordinates.

Filtering:
  - keep words that look like lot numbers (1–4 digits) or known special tags
    (e.g. "HOA", "OPEN SPACE A")
  - drop low-confidence noise
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path

import fitz

DEFAULT_OCR_DPI = 300
DEFAULT_MIN_CONFIDENCE = 60   # 0–100; tesseract's `conf` field
LOT_NUM_RE = re.compile(r"^\d{1,4}$")
# A few tokens we know appear as standalone labels on plats
SPECIAL_LABEL_RE = re.compile(r"^(HOA|OPEN\s*SPACE|COMMON\s*AREA)\b", re.IGNORECASE)


@dataclass
class OcrLabel:
    text: str
    x: float            # PDF-page x in points
    y: float            # PDF-page y in points (Y grows down)
    width: float
    height: float
    confidence: float   # 0–100


def ocr_page(
    pdf_path: Path,
    page_num: int,
    dpi: int = DEFAULT_OCR_DPI,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> list[OcrLabel]:
    """Render the page and OCR it; return label boxes in PDF-point coords."""
    try:
        import pytesseract
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError(
            "OCR requires pytesseract and Pillow. Install with `pip install pytesseract pillow` "
            "and the tesseract binary (e.g. `brew install tesseract`)."
        ) from exc

    doc = fitz.open(str(pdf_path))
    try:
        page = doc[page_num]
        zoom = dpi / 72.0
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
    finally:
        doc.close()

    out: list[OcrLabel] = []
    n = len(data["text"])
    for i in range(n):
        txt = (data["text"][i] or "").strip()
        if not txt:
            continue
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            continue
        if conf < min_confidence:
            continue
        # Pixel coords from tesseract → PDF points (divide by zoom)
        left = data["left"][i] / zoom
        top = data["top"][i] / zoom
        w = data["width"][i] / zoom
        h = data["height"][i] / zoom
        out.append(OcrLabel(
            text=txt,
            x=left + w / 2,
            y=top + h / 2,
            width=w,
            height=h,
            confidence=conf,
        ))
    return out


def filter_lot_numbers(
    labels: list[OcrLabel],
    *,
    min_height: float = 8.0,
) -> list[OcrLabel]:
    """Keep only labels whose text looks like a lot identifier.

    Plats render lot numbers in a distinctly larger font than dimension
    callouts (radii, bearings, distances). On a page rendered at 72 dpi,
    real lot labels are typically 9–11 pt tall; dimension callouts are
    4–7 pt. The default `min_height=8.0` separates them cleanly.
    """
    out: list[OcrLabel] = []
    for lb in labels:
        if lb.height < min_height:
            continue
        if LOT_NUM_RE.match(lb.text):
            out.append(lb)
        elif SPECIAL_LABEL_RE.match(lb.text):
            out.append(lb)
    return out
