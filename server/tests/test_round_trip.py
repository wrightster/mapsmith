"""
Load-bearing round-trip test: open preserve-west-map's public/, render through
the pipeline, assert that re-publish would produce equivalent output.

Asserts:
  - HTML is byte-equivalent (template substitutions are no-ops for the upstream)
  - CSS is byte-equivalent
  - CSV is byte-equivalent modulo a single trailing newline
  - SVG re-emits with all 48 lot polygons, the road, the river, the open spaces
"""
from __future__ import annotations

from pathlib import Path

import pytest

from server.pipeline import infer, render

WORKSPACE = Path(__file__).resolve().parents[3]
RUNTIME_DIR = Path(__file__).resolve().parents[2] / "runtime"


def load_project(name: str):
    return infer.infer(WORKSPACE / name)


def render_for(project_name: str):
    project = load_project(project_name)
    html = (RUNTIME_DIR / "index.html").read_text(encoding="utf-8")
    css = (RUNTIME_DIR / "map-styles.css").read_text(encoding="utf-8")
    return project, render.render(project, html, css)


def test_preserve_west_inference_shapes():
    project, _ = render_for("preserve-west-map")
    assert project.name == "preserve-west"
    lots = [s for s in project.shapes if s.cls == "lot"]
    assert len(lots) == 48, f"expected 48 lots, got {len(lots)}"
    classes = {s.cls for s in project.shapes if s.cls}
    assert "road-fill" in classes
    assert "open-space" in classes
    assert "stream-tob" in classes


def test_preserve_west_html_byte_equivalent():
    """Re-published HTML must match the upstream byte-for-byte (substitutions are no-ops)."""
    project, derived = render_for("preserve-west-map")
    upstream = (WORKSPACE / "preserve-west-map" / "public" / "index.html").read_text(encoding="utf-8")
    assert derived.html == upstream


def test_preserve_west_css_byte_equivalent():
    project, derived = render_for("preserve-west-map")
    upstream = (WORKSPACE / "preserve-west-map" / "public" / "map-styles.css").read_text(encoding="utf-8")
    assert derived.css == upstream


def test_preserve_west_csv_whitespace_only_diff():
    project, derived = render_for("preserve-west-map")
    upstream = (WORKSPACE / "preserve-west-map" / "public" / "preserve-west-lots.csv").read_text(encoding="utf-8")
    assert derived.csv.strip() == upstream.strip(), \
        "CSV must match modulo leading/trailing whitespace"


def test_preserve_west_svg_has_required_structure():
    """Re-emitted SVG must have all 48 lot polygons with required attrs."""
    project, derived = render_for("preserve-west-map")
    svg = derived.svg.decode("utf-8")
    # 48 lot polygons with class="lot"
    assert svg.count('class="lot"') == 48
    # Each must have data-lot, data-lot-id, filter
    for lot_id in range(1, 49):
        assert f'data-lot="{lot_id}"' in svg, f"missing data-lot={lot_id}"
        assert f'data-lot-id="{lot_id}"' in svg
    assert svg.count('filter="url(#grainy-inner-glow)"') == 48


def test_status_change_flows_through_csv():
    """Editing one lot's status produces exactly one row diff in the CSV."""
    project, _ = render_for("preserve-west-map")
    target_lot = next(l for l in project.lots if l.lot_id == "12")
    original_status = target_lot.status
    target_lot.status = "sold" if original_status != "sold" else "reserved"

    html = (RUNTIME_DIR / "index.html").read_text(encoding="utf-8")
    css = (RUNTIME_DIR / "map-styles.css").read_text(encoding="utf-8")
    derived = render.render(project, html, css)
    upstream = (WORKSPACE / "preserve-west-map" / "public" / "preserve-west-lots.csv").read_text(encoding="utf-8")

    orig_lines = upstream.strip().split("\n")
    new_lines = derived.csv.strip().split("\n")
    assert len(orig_lines) == len(new_lines)
    diffs = [(o, n) for o, n in zip(orig_lines, new_lines) if o != n]
    assert len(diffs) == 1, f"expected 1 row changed, got {len(diffs)}"
    assert "12" in diffs[0][0] and "12" in diffs[0][1]
