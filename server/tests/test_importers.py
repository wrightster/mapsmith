"""DXF importer + import_rules application.

Builds a tiny DXF in memory via ezdxf so we don't need a checked-in fixture.
The model space holds one entity per supported type, on two distinct layers,
so we can also exercise distinct_layers() and apply_import_rules().
"""
from __future__ import annotations

import io

import ezdxf
import pytest

from server.importers import dxf as dxf_importer
from server.importers.svg_clean import Candidate
from server.schema.mapsmith_schema import ImportRule


def _build_dxf_bytes() -> bytes:
    doc = ezdxf.new(setup=True)
    msp = doc.modelspace()
    # LOTS layer: one closed polyline (becomes polygon) and one open polyline
    msp.add_lwpolyline(
        [(0, 0), (10, 0), (10, 10), (0, 10)], close=True,
        dxfattribs={"layer": "LOTS"},
    )
    msp.add_lwpolyline(
        [(20, 0), (30, 0), (30, 10)], close=False,
        dxfattribs={"layer": "LOTS"},
    )
    # ROADS layer: a line and a circle
    msp.add_line((0, 0), (40, 40), dxfattribs={"layer": "ROADS"})
    msp.add_circle((50, 50), 5, dxfattribs={"layer": "ROADS"})
    # LABELS layer: a text label
    msp.add_text("Lot 1", dxfattribs={"layer": "LABELS", "height": 1.5}) \
        .set_placement((5, 5))

    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def test_parse_dxf_yflips_and_types():
    result = dxf_importer.parse_dxf_bytes(_build_dxf_bytes())
    by_type: dict[str, list[Candidate]] = {}
    for c in result.candidates:
        by_type.setdefault(c.type, []).append(c)

    # Closed LWPOLYLINE → polygon, open → polyline
    polys = by_type.get("polygon", [])
    plines = by_type.get("polyline", [])
    assert len(polys) == 1, f"expected 1 polygon, got {len(polys)}"
    assert len(plines) == 1, f"expected 1 polyline, got {len(plines)}"

    # Y flip: original y=0..10 should land at y=-10..0
    poly_pts = polys[0].geometry["points"]
    ys = [float(pair.split(",")[1]) for pair in poly_pts.split()]
    assert min(ys) == -10 and max(ys) == 0, f"y not flipped: {ys}"

    # LINE entity preserved as type=line, with Y flipped end coords
    lines = by_type.get("line", [])
    assert len(lines) == 1
    ln = lines[0].geometry
    assert ln["x1"] == 0 and ln["y1"] == 0
    assert ln["x2"] == 40 and ln["y2"] == -40

    # CIRCLE: cy negated, radius preserved
    circles = by_type.get("circle", [])
    assert len(circles) == 1
    assert circles[0].geometry == {"cx": 50, "cy": -50, "r": 5}

    # TEXT: y negated, text preserved
    texts = by_type.get("text", [])
    assert len(texts) == 1
    assert texts[0].text == "Lot 1"
    assert texts[0].geometry["y"] == -5


def test_dxf_layers_attached_and_distinct():
    result = dxf_importer.parse_dxf_bytes(_build_dxf_bytes())
    layers = dxf_importer.distinct_layers(result)
    assert set(layers) == {"LOTS", "ROADS", "LABELS"}
    # Every candidate carries its source_layer
    for c in result.candidates:
        assert c.source_layer in {"LOTS", "ROADS", "LABELS"}


def test_dxf_viewbox_covers_all_geometry():
    result = dxf_importer.parse_dxf_bytes(_build_dxf_bytes())
    vb = result.viewBox
    assert vb is not None
    # Min x ≈ 0 (with 2% padding); max y ≈ 0; min y ≈ -55 (circle bottom);
    # max x ≈ 55 (circle right). Allow slack for padding.
    assert vb.x <= 0
    assert vb.y <= -55
    assert vb.x + vb.w >= 55
    assert vb.y + vb.h >= 0


def test_apply_import_rules_sets_inferred_class_by_layer():
    result = dxf_importer.parse_dxf_bytes(_build_dxf_bytes())
    # Pre-condition: nothing classified yet
    assert all(c.inferred_class is None for c in result.candidates)

    rules = [
        ImportRule(match={"source_layer": "LOTS"}, assign={"class": "lot"}),
        ImportRule(match={"source_layer": "ROADS"}, assign={"class": "road-fill"}),
    ]
    dxf_importer.apply_import_rules(result.candidates, rules)

    by_layer: dict[str, list[Candidate]] = {}
    for c in result.candidates:
        by_layer.setdefault(c.source_layer or "", []).append(c)

    assert all(c.inferred_class == "lot" for c in by_layer["LOTS"])
    assert all(c.inferred_class == "road-fill" for c in by_layer["ROADS"])
    # Unmatched layer stays None
    assert all(c.inferred_class is None for c in by_layer["LABELS"])


def test_apply_import_rules_accepts_dicts():
    """The /api/projects/.../import-rules endpoint passes plain dicts in tests
    of the route layer — apply_import_rules must accept either dataclass or dict."""
    result = dxf_importer.parse_dxf_bytes(_build_dxf_bytes())
    dxf_importer.apply_import_rules(
        result.candidates,
        [{"match": {"source_layer": "LOTS"}, "assign": {"class": "lot"}}],
    )
    lots = [c for c in result.candidates if c.source_layer == "LOTS"]
    assert lots and all(c.inferred_class == "lot" for c in lots)


def test_lwpolyline_bulge_tessellates_to_curve():
    """Bulge-encoded arcs in LWPOLYLINE/POLYLINE must produce intermediate
    vertices, not collapse to a chord between the bulge endpoints."""
    doc = ezdxf.new(setup=True)
    msp = doc.modelspace()
    # Two-vertex closed polyline where the segment carries a bulge of 1.0
    # (a half-circle). With the fix, flattening should produce many points;
    # without it, we'd get just the two endpoints.
    msp.add_lwpolyline(
        [(0, 0, 0, 0, 1.0), (10, 0, 0, 0, 1.0)],
        format="xyseb", close=True,
        dxfattribs={"layer": "ROADS"},
    )
    buf = io.StringIO()
    doc.write(buf)
    result = dxf_importer.parse_dxf_bytes(buf.getvalue().encode("utf-8"), tessellation_distance=0.1)

    polys = [c for c in result.candidates if c.type in ("polygon", "polyline")]
    assert len(polys) == 1
    pts = polys[0].geometry["points"].split()
    assert len(pts) > 5, f"bulge segment did not tessellate (got {len(pts)} pts)"
    # Curve should excurse off the chord (y != 0 somewhere).
    ys = [float(p.split(",")[1]) for p in pts]
    assert max(abs(y) for y in ys) > 1.0, "tessellated path stayed on the chord"


def test_empty_dxf_yields_default_viewbox():
    doc = ezdxf.new()
    buf = io.StringIO()
    doc.write(buf)
    result = dxf_importer.parse_dxf_bytes(buf.getvalue().encode("utf-8"))
    assert result.candidates == []
    assert result.viewBox is not None
    assert (result.viewBox.w, result.viewBox.h) == (1000.0, 1000.0)
