# Mapsmith

Local authoring tool for interactive lot-map sites — sibling to `preserve-west-map/` and `tennyson_map/` in this workspace.

Drop in an SVG (or DXF/DWG), pick which shapes are lots vs roads vs streams, fill out the lot/builder table, and publish a runnable map that the existing runtime serves unchanged.

## Quick start

```bash
# Python deps
pip install -e .[dev]

# Node deps + build the SPA bundle
npm install
npm run build

# Boot the server (serves API + SPA at http://localhost:8770/)
python -m server.mapsmith_server
```

Open http://localhost:8770/ and either:
- **New project** → pick an output folder, name it, upload source SVG.
- **Open existing** → point at one of the existing projects (`preserve-west-map/` or `tennyson_map/`); the server infers a `mapsmith.json` from the `public/` folder.

## Layout

```
server/         Python backend (stdlib http.server, port 8770)
runtime/        Canonical runtime (index.html + map-styles.css). Edit here; published copies flow out via `mapsmith publish`.
web/            Authoring SPA (vanilla TS + Vite-built bundle)
scripts/        One-shot scripts: migrate-runtime, scaffold-project, dev.sh
examples/       Tutorials
```

## Project model

Each map project has a `mapsmith.json` at its root — the canonical source of truth. The published files in `public/` (`{name}-map.svg`, `{name}-lots.csv`, `map-styles.css`, `index.html`) are *derived* from `mapsmith.json` on `publish`.

See `docs/schema.md` for the full schema, or just look at a generated `mapsmith.json`.

## Phase status

- ✅ Phase 1: SVG → publish thin slice
- ✅ Phase 2: DXF + DWG ingest
- ✅ Phase 3: SSE-driven live preview
- ✅ Phase 4: Theme + overlay alignment
- 🚧 Phase 5: Open existing project + diff publish
- 🚧 Phase 6: Polish + verification
