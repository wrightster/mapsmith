# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Mapsmith is a local web app that authors interactive lot-map sites for the existing subdivision projects in `/Users/mw/Projects/github/maps/`. It is *not* a runtime — the runtime is the published `index.html` + SVG + CSV, identical to what the sibling `preserve-west-map/` and `tennyson_map/` repos serve today.

## Hard contract

The artifacts the publisher emits **must** match what the existing runtime expects:

- `{name}-map.svg` — lot polygons must have `class="lot"`, `data-lot="{id}"`, `data-lot-id="{id}"`, `filter="url(#grainy-inner-glow)"`. Non-lot shapes use specific class names: `road-fill`, `road-interior`, `road-edge`, `stream-tob`, `stream-buffer`, `easement`, `open-space`, `lot-boundary`, `plat-line`. Layered render order matters (topo bg → lot fills → roads → streams → easements → open-space → boundaries → plat-lines → label groups).
- `{name}-lots.csv` — exact 12-column header (in order): `lot_id, lot_number, acres, status, builder_name, builder_short, builder_contact, builder_address, builder_phone, builder_email, builder_color, builder_border`. `status` ∈ {available, sold, reserved}.
- `map-styles.css` — defines runtime classes + CSS vars `--glow-color`, `--glow-opacity`, `--builder-gap`, `--builder-band`.
- `index.html` — the runtime. Lives canonically in `runtime/index.html`, copied verbatim to projects on publish.

The 12-column CSV header is pinned as `EXACT_HEADER` in `server/schema/csv_io.py`. **Do not change it casually** — every existing runtime depends on it.

## Single source of truth: `mapsmith/runtime/`

Phase 1 onwards: `runtime/index.html` and `runtime/map-styles.css` are canonical. Edits to the runtime happen here, then flow back to the subdivision repos via `mapsmith publish`. The original `preserve-west-map/public/index.html` is *frozen as a baseline* — round-trip tests assert that re-publishing it byte-equivalently still works.

## Key architectural choices

- **Stack**: Python stdlib `http.server` (port 8770) + vanilla TS / Vite frontend. No FastAPI, no React. Reasons: matches the workspace ethos, and the runtime template is vanilla — we want the authoring tool to share code with it, not diverge.
- **Persistence**: `mapsmith.json` in each project folder is canonical; SVG/CSV/CSS/HTML are *derived* on publish.
- **Publish safety**: never overwrite `public/` directly. Build into `public.next/`, show a structural diff, atomic-rename on commit, snapshot the previous `public/` to `.mapsmith/backups/{ts}/`.
- **Single-origin preview**: the server statically serves the Vite-built SPA on the same port as the API, so the preview iframe shares an origin (no CORS, no SSE pain).

## Layer mappings the publisher must honor

When walking shapes from `mapsmith.json` to emit `{name}-map.svg`, classes map to specific render-order layers:

```
1. (bg) image overlays (topo, plat) — JS-injected at runtime
2. .lot polygons (with filter="url(#grainy-inner-glow)")
3. .road-fill .road-interior .road-edge polygons/polylines
4. .stream-tob (polyline) .stream-buffer (polygon)
5. .easement (polyline, dashed)
6. .open-space (polygon, semitransparent green)
7. .lot-boundary (thin survey lines)
8. .plat-line (dashed historical lines)
9. JS-injected: <g id="lot-stroke-layer"></g>, <g id="lot-highlight-layer"></g>
10. <g class="labels"> with .area-label, .road-label, .lot-label-group
```

`server/pipeline/render.py` is responsible for emitting in this order.

## Where to look first when changing X

- **Runtime drift suspected** → diff `runtime/index.html` vs. `preserve-west-map/public/index.html`. Run `server/tests/test_round_trip.py`.
- **CSV column added** → bump `EXACT_HEADER` in `server/schema/csv_io.py`, write a migration in `server/schema/version.py`, update `runtime/index.html`'s `parseCSV()`.
- **New class on the runtime** → add to the layer-order table above, to `server/pipeline/render.py`, to `runtime/map-styles.css`.
- **Number formatting** → goes through one helper (`fmt(n)` in `server/pipeline/render.py`); never use `str(n)` for SVG coords.
