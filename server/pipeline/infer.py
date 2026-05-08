"""
Reverse-engineer a Project from an existing public/ folder.

Phase 1 only handles the cases needed by the round-trip test: read
{name}-map.svg + {name}-lots.csv, build a Project that re-publishes equivalently.
Phase 5 extends this to inferring CSS vars, overlay matrices, and richer assets.
"""
from __future__ import annotations

import re
from pathlib import Path

from server.importers.svg_clean import parse_candidates
from server.schema import csv_io
from server.schema.mapsmith_schema import (
    Builder,
    ImportRule,
    Lot,
    Overlay,
    Overlays,
    Project,
    Shape,
    ViewBox,
    now_utc,
)


def detect_project(project_root: Path) -> tuple[str, Path] | None:
    """Locate the published map SVG. Returns (name, dir) or None.

    When multiple `*-map.svg` files exist in the same dir (e.g. a fork that
    kept the original alongside the new map), prefer the one whose stem
    matches the project_root folder name.
    """
    folder_name = project_root.name.lower()
    for candidate_dir in (project_root / "public", project_root):
        if not candidate_dir.is_dir():
            continue
        svgs = sorted(candidate_dir.glob("*-map.svg"))
        if not svgs:
            continue

        def score(p: Path) -> int:
            stem = p.stem.removesuffix("-map").lower()
            if stem == folder_name:
                return 0
            if folder_name.startswith(stem) or stem.startswith(folder_name.removesuffix("-map")):
                return 1
            return 2

        svgs.sort(key=score)
        svg = svgs[0]
        name = svg.stem.removesuffix("-map")
        return name, candidate_dir
    return None


def infer(project_root: Path) -> Project:
    detected = detect_project(project_root)
    if not detected:
        raise FileNotFoundError(
            f"No '*-map.svg' found in {project_root} or {project_root/'public'}"
        )
    name, public_dir = detected
    target_layout = "public" if public_dir.name == "public" else "flat"

    svg_text = (public_dir / f"{name}-map.svg").read_text(encoding="utf-8")
    csv_path = public_dir / f"{name}-lots.csv"
    csv_text = csv_path.read_text(encoding="utf-8") if csv_path.exists() else None

    parsed = parse_candidates(svg_text)
    vb = ViewBox(
        x=parsed.viewBox.x if parsed.viewBox else 0,
        y=parsed.viewBox.y if parsed.viewBox else 0,
        w=parsed.viewBox.w if parsed.viewBox else 1000,
        h=parsed.viewBox.h if parsed.viewBox else 1000,
    )

    shapes: list[Shape] = []
    for c in parsed.candidates:
        shapes.append(Shape(
            id=c.id,
            type=c.type,
            geometry=c.geometry,
            enabled=True,
            source_id=c.source_id,
            source_layer=c.source_layer,
            cls=c.inferred_class,
            lot_id=c.inferred_lot_id,
            label=c.text,
        ))

    lots: list[Lot] = []
    builders: list[Builder] = []
    if csv_text:
        parsed_csv = csv_io.read(csv_text)
        builder_id_by_name: dict[str, str] = {}
        for b in parsed_csv.builders:
            bid = _slugify(b.name) or f"b{len(builders)+1}"
            builders.append(Builder(
                id=bid, name=b.name, short=b.short, contact=b.contact,
                address=b.address, phone=b.phone, email=b.email,
                color=b.color, border=b.border,
            ))
            builder_id_by_name[b.name] = bid

        for r in parsed_csv.rows:
            lots.append(Lot(
                lot_id=r.lot_id,
                lot_number=r.lot_number,
                acres=r.acres,
                status=r.status or "available",
                builder_ref=builder_id_by_name.get(r.builder_name) if r.builder_name else None,
            ))

    # Pull display + short names + overlay matrices from the existing index.html
    # if present, so re-publishing produces a byte-equivalent runtime.
    index_html = public_dir / "index.html"
    display_name, short_name = _names_from_html(index_html, name)
    overlays = _overlays_from_html(index_html)

    return Project(
        name=name,
        display_name=display_name,
        short_name=short_name,
        target_layout=target_layout,
        created_at=now_utc(),
        updated_at=now_utc(),
        viewBox=vb,
        overlays=overlays,
        shapes=shapes,
        lots=lots,
        builders=builders,
    )


_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(s: str) -> str:
    return _SLUG_RE.sub("-", s.lower()).strip("-")


def _short_name_guess(name: str) -> str:
    return " ".join(w.capitalize() for w in name.split("-"))


_TITLE_RE = re.compile(r"<title>([^<]*)</title>", re.IGNORECASE)
_H1_RE = re.compile(r"<h1[^>]*>([^<]*)</h1>", re.IGNORECASE)


def _names_from_html(html_path: Path, name: str) -> tuple[str, str]:
    """Read display + short names from an existing index.html, with fallbacks."""
    fallback = _short_name_guess(name)
    if not html_path.exists():
        return fallback, fallback
    text = html_path.read_text(encoding="utf-8", errors="replace")
    m = _TITLE_RE.search(text)
    display = m.group(1).strip() if m else fallback
    h1 = _H1_RE.search(text)
    short = h1.group(1).strip() if h1 else display
    return display, short


# matrix indices for [a,b,c,d,e,f] = [sx,_,_,sy,tx,ty]
_M_IDX = {"SX": 0, "SY": 3, "TX": 4, "TY": 5}

_PLAT_CONST_RE = re.compile(r"const\s+BASE_(SX|SY|TX|TY)\s*=\s*(-?\d+(?:\.\d+)?)\s*;")
_TOPO_CONST_RE = re.compile(r"const\s+TOPO_BASE_(SX|SY|TX|TY)\s*=\s*(-?\d+(?:\.\d+)?)\s*;")


def _overlays_from_html(html_path: Path) -> Overlays:
    """Parse the BASE_S{X,Y}/T{X,Y} and TOPO_BASE_* JS constants out of the runtime
    index.html so that re-publishing emits the same numbers byte-for-byte."""
    plat = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    topo = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    if not html_path.exists():
        return Overlays(plat=Overlay(matrix=plat), topo=Overlay(matrix=topo))
    text = html_path.read_text(encoding="utf-8", errors="replace")
    for m in _PLAT_CONST_RE.finditer(text):
        plat[_M_IDX[m.group(1)]] = float(m.group(2))
    for m in _TOPO_CONST_RE.finditer(text):
        topo[_M_IDX[m.group(1)]] = float(m.group(2))
    return Overlays(plat=Overlay(matrix=plat), topo=Overlay(matrix=topo))
