"""
Pure render: (Project, runtime files) → derived bytes.

Used by both publish.py (to write public.next/) and the preview endpoint.
No filesystem writes here — just bytes in, bytes out.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from lxml import etree

from server.schema.csv_io import EXACT_HEADER, LotRow, write as csv_write
from server.schema.mapsmith_schema import Project, Shape

NS = "http://www.w3.org/2000/svg"
NSD = "{" + NS + "}"

# Render order: classes appearing earlier are emitted earlier (further "back").
# An emitted shape with a class not in the table is appended at the very end of
# the geometry layer (after plat-line), before the JS-injected layers.
LAYER_ORDER = [
    "lot",            # filled lot polygons (with grainy filter)
    "road-fill",
    "road-interior",
    "road-edge",
    "stream-buffer",
    "stream-tob",
    "easement",
    "open-space",
    "lot-boundary",
    "plat-line",
]

LABEL_CLASSES = {"area-label", "road-label", "lot-label-num", "lot-label-acres"}


@dataclass
class DerivedFiles:
    svg: bytes
    csv: str
    css: str
    html: str


# ──────────────────────────────────────────────────────────────────
# Public API
# ──────────────────────────────────────────────────────────────────

def render(project: Project, runtime_html: str, runtime_css: str) -> DerivedFiles:
    """Build the four derived artifacts from a project + runtime templates."""
    svg = _render_svg(project)
    csv_text = _render_csv(project)
    css = _render_css(project, runtime_css)
    html = _render_html(project, runtime_html)
    return DerivedFiles(svg=svg, csv=csv_text, css=css, html=html)


# ──────────────────────────────────────────────────────────────────
# SVG
# ──────────────────────────────────────────────────────────────────

def _render_svg(project: Project) -> bytes:
    nsmap = {None: NS, "xlink": "http://www.w3.org/1999/xlink"}
    root = etree.Element(NSD + "svg", nsmap=nsmap)
    root.set("id", "map-svg")
    root.set("version", "1.1")
    vb = project.viewBox
    root.set("viewBox", f"{_fmt(vb.x)} {_fmt(vb.y)} {_fmt(vb.w)} {_fmt(vb.h)}")

    main_g = etree.SubElement(root, NSD + "g")

    enabled = [s for s in project.shapes if s.enabled and s.cls and s.cls not in LABEL_CLASSES]
    for shape in _ordered_shapes(enabled):
        main_g.append(_emit_shape(shape, project))

    # JS-injected stroke / highlight layers (kept empty)
    stroke_g = etree.SubElement(root, NSD + "g")
    stroke_g.set("id", "lot-stroke-layer")
    highlight_g = etree.SubElement(root, NSD + "g")
    highlight_g.set("id", "lot-highlight-layer")

    # Labels group (text shapes go here; JS may inject more at runtime)
    labels_g = etree.SubElement(root, NSD + "g")
    labels_g.set("class", "labels")
    for shape in project.shapes:
        if shape.enabled and shape.cls in LABEL_CLASSES:
            labels_g.append(_emit_shape(shape, project))

    return etree.tostring(
        root, pretty_print=True, xml_declaration=True, encoding="UTF-8"
    )


def _ordered_shapes(shapes: Iterable[Shape]) -> list[Shape]:
    by_class: dict[str, list[Shape]] = {}
    for s in shapes:
        by_class.setdefault(s.cls or "_", []).append(s)
    out: list[Shape] = []
    for cls in LAYER_ORDER:
        out.extend(by_class.pop(cls, []))
    # Trailing classes (custom user types): append in deterministic order
    for cls in sorted(by_class.keys()):
        out.extend(by_class[cls])
    return out


def _emit_shape(shape: Shape, project: Project) -> etree._Element:
    el = etree.Element(NSD + shape.type)
    if shape.id:
        el.set("id", shape.id)
    if shape.cls:
        el.set("class", shape.cls)
    if shape.cls == "lot" and shape.lot_id is not None:
        el.set("data-lot", str(shape.lot_id))
        el.set("data-lot-id", str(shape.lot_id))
        el.set("filter", "url(#grainy-inner-glow)")
    g = shape.geometry or {}
    for attr in ("points", "d", "transform"):
        if attr in g and g[attr] is not None and g[attr] != "":
            el.set(attr, str(g[attr]))
    for attr in ("x", "y", "width", "height", "cx", "cy", "r", "rx", "ry", "x1", "y1", "x2", "y2"):
        if attr in g and g[attr] is not None:
            el.set(attr, _fmt(float(g[attr])))
    if shape.transform:
        el.set("transform", shape.transform)
    if shape.type == "text" and shape.label:
        el.text = shape.label
    for k, v in (shape.extra_attrs or {}).items():
        el.set(k, str(v))
    return el


def _fmt(n: float) -> str:
    if abs(n - round(n)) < 1e-9:
        return str(int(round(n)))
    return f"{n:.6g}"


# ──────────────────────────────────────────────────────────────────
# CSV
# ──────────────────────────────────────────────────────────────────

def _render_csv(project: Project) -> str:
    builders_by_id = {b.id: b for b in project.builders}
    rows: list[LotRow] = []
    for lot in project.lots:
        b = builders_by_id.get(lot.builder_ref) if lot.builder_ref else None
        rows.append(LotRow(
            lot_id=str(lot.lot_id),
            lot_number=str(lot.lot_number),
            acres=str(lot.acres),
            status=lot.status,
            builder_name=b.name if b else "",
            builder_short=b.short if b else "",
            builder_contact=b.contact if b else "",
            builder_address=b.address if b else "",
            builder_phone=b.phone if b else "",
            builder_email=b.email if b else "",
            builder_color=b.color if b else "",
            builder_border=b.border if b else "",
        ))
    assert tuple(EXACT_HEADER) == EXACT_HEADER  # belt + suspenders
    return csv_write(rows)


# ──────────────────────────────────────────────────────────────────
# CSS — substitute :root CSS vars
# ──────────────────────────────────────────────────────────────────

def _render_css(project: Project, runtime_css: str) -> str:
    out = runtime_css
    for var, value in project.theme.css_vars.items():
        # Replace `<var>: <whatever>;` lines inside :root.
        pattern_value = str(value)
        # Use a regex-free pass: find each "  <var>: ...;" occurrence and replace.
        out = _replace_css_var(out, var, pattern_value)
    return out


def _replace_css_var(css: str, name: str, value: str) -> str:
    import re
    pattern = re.compile(rf"({re.escape(name)}\s*:\s*)([^;]*)(;)")
    return pattern.sub(rf"\g<1>{value}\g<3>", css, count=1)


# ──────────────────────────────────────────────────────────────────
# HTML — string substitution against the canonical runtime template
# ──────────────────────────────────────────────────────────────────

# Tokens in `runtime/index.html` that the publisher rewrites for non-preserve-west projects.
# Each entry: (literal, replacement-builder taking Project).
HTML_SUBS = [
    ("preserve-west-map.svg", lambda p: f"{p.name}-map.svg"),
    ("preserve-west-lots.csv", lambda p: f"{p.name}-lots.csv"),
    ("preserve-west-excl-tree-edges", lambda p: f"{p.name}-excl-tree-edges"),
    ("Preserve West — Phase One", lambda p: p.display_name or p.name),
    # Note: "Preserve West" alone (h1, alt) is tricky because it's a substring of
    # "Preserve West — Phase One". We do the longer substitution first and then
    # replace remaining "Preserve West" references with short_name.
    ("Preserve West", lambda p: p.short_name or p.display_name or p.name),
    ("svg/PreserveWest_Map_Logo_web.svg",
     lambda p: p.assets.logo_svg or "svg/PreserveWest_Map_Logo_web.svg"),
]


def _render_html(project: Project, runtime_html: str) -> str:
    out = runtime_html
    for literal, builder in HTML_SUBS:
        replacement = builder(project)
        if replacement != literal:
            out = out.replace(literal, replacement)
    out = _sub_overlay_matrices(out, project)
    return out


# matrix index map for SVG matrix(a,b,c,d,e,f) → [sx, _, _, sy, tx, ty]
_M_IDX = {"SX": 0, "SY": 3, "TX": 4, "TY": 5}

import re as _re

_PLAT_CONST_RE = _re.compile(
    r"(const\s+BASE_(SX|SY|TX|TY)\s*=\s*)(-?\d+(?:\.\d+)?)(\s*;)"
)
_TOPO_CONST_RE = _re.compile(
    r"(const\s+TOPO_BASE_(SX|SY|TX|TY)\s*=\s*)(-?\d+(?:\.\d+)?)(\s*;)"
)


def _sub_overlay_matrices(html: str, project: Project) -> str:
    """Rewrite the BASE_S{X,Y}/T{X,Y} and TOPO_BASE_* JS constants from project
    overlay matrices. When a constant's existing literal already equals the
    desired float value, the literal is left untouched — so a project that
    matches the upstream runtime re-emits byte-equivalently."""
    plat_m = list(project.overlays.plat.matrix or [1, 0, 0, 1, 0, 0])
    topo_m = list(project.overlays.topo.matrix or [1, 0, 0, 1, 0, 0])

    def make_repl(matrix: list[float]):
        def repl(m: _re.Match) -> str:
            var = m.group(2)
            target = float(matrix[_M_IDX[var]])
            existing = float(m.group(3))
            if abs(existing - target) < 1e-9:
                return m.group(0)
            return f"{m.group(1)}{_fmt(target)}{m.group(4)}"
        return repl

    html = _PLAT_CONST_RE.sub(make_repl(plat_m), html)
    html = _TOPO_CONST_RE.sub(make_repl(topo_m), html)
    return html
