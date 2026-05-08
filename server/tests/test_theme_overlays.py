"""Theme css_var substitution + overlay matrix substitution.

Round-trip preservation is already covered by test_round_trip; these tests
prove the inverse — that *changing* a theme value or overlay matrix actually
flows into the rendered output.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from server.pipeline import infer, render
from server.schema.mapsmith_schema import Overlay

WORKSPACE = Path(__file__).resolve().parents[3]
RUNTIME_DIR = Path(__file__).resolve().parents[2] / "runtime"


def _render(project):
    html = (RUNTIME_DIR / "index.html").read_text(encoding="utf-8")
    css = (RUNTIME_DIR / "map-styles.css").read_text(encoding="utf-8")
    return render.render(project, html, css)


# ──────────────────────────────────────────────────────────────────
# Theme css_var substitution
# ──────────────────────────────────────────────────────────────────

def test_glow_color_override_flows_into_css():
    project = infer.infer(WORKSPACE / "preserve-west-map")
    project.theme.css_vars["--glow-color"] = "#ff8800"
    derived = _render(project)
    assert "--glow-color:   #ff8800;" in derived.css or \
           "--glow-color: #ff8800;" in derived.css, \
           "expected --glow-color override to land in :root"
    # Original color must NOT remain
    assert "#6a8a52" not in derived.css.split("--glow-color")[1].split(";")[0]


def test_builder_band_override_flows_into_css():
    project = infer.infer(WORKSPACE / "preserve-west-map")
    project.theme.css_vars["--builder-band"] = 7
    derived = _render(project)
    # The variable line must show the new value
    line = next(l for l in derived.css.splitlines() if "--builder-band" in l)
    assert "7" in line


# ──────────────────────────────────────────────────────────────────
# Overlay matrix infer + substitute
# ──────────────────────────────────────────────────────────────────

def test_infer_pulls_plat_matrix_from_runtime_html():
    project = infer.infer(WORKSPACE / "preserve-west-map")
    plat = project.overlays.plat.matrix
    # Per runtime/index.html: BASE_SX=0.3, BASE_SY=0.3, BASE_TX=-61.3, BASE_TY=70.5
    assert plat[0] == pytest.approx(0.3)
    assert plat[3] == pytest.approx(0.3)
    assert plat[4] == pytest.approx(-61.3)
    assert plat[5] == pytest.approx(70.5)


def test_infer_pulls_topo_matrix_from_runtime_html():
    project = infer.infer(WORKSPACE / "preserve-west-map")
    topo = project.overlays.topo.matrix
    # Per runtime/index.html: TOPO_BASE_SX=1.0, SY=1.0, TX=0, TY=0
    assert topo[0] == pytest.approx(1.0)
    assert topo[3] == pytest.approx(1.0)
    assert topo[4] == pytest.approx(0)
    assert topo[5] == pytest.approx(0)


def test_changing_plat_matrix_rewrites_html_constants():
    project = infer.infer(WORKSPACE / "preserve-west-map")
    project.overlays.plat = Overlay(matrix=[0.42, 0, 0, 0.42, -10, 25])
    derived = _render(project)
    assert "const BASE_SX = 0.42;" in derived.html
    assert "const BASE_SY = 0.42;" in derived.html
    assert "const BASE_TX = -10;" in derived.html
    assert "const BASE_TY = 25;" in derived.html
    # Old values must NOT remain
    assert "const BASE_SX = 0.3;" not in derived.html
    assert "const BASE_TX = -61.3;" not in derived.html


def test_changing_topo_matrix_rewrites_html_constants():
    project = infer.infer(WORKSPACE / "preserve-west-map")
    project.overlays.topo = Overlay(matrix=[2.0, 0, 0, 2.0, 100, -50])
    derived = _render(project)
    assert "const TOPO_BASE_SX = 2;" in derived.html
    assert "const TOPO_BASE_SY = 2;" in derived.html
    assert "const TOPO_BASE_TX = 100;" in derived.html
    assert "const TOPO_BASE_TY = -50;" in derived.html


def test_unchanged_overlay_matrix_preserves_runtime_literal_format():
    """The substitution leaves a constant alone when the matrix value already
    equals the literal — keeps `1.0` as `1.0` rather than rewriting to `1`."""
    project = infer.infer(WORKSPACE / "preserve-west-map")
    derived = _render(project)
    # Topo defaults: SX=1.0 (with .0), TX=0 (no .0). Both literal forms preserved.
    assert "const TOPO_BASE_SX = 1.0;" in derived.html
    assert "const TOPO_BASE_TX = 0;" in derived.html
