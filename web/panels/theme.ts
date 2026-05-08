// Theme panel: CSS vars + overlay matrices.
//
// Mutations debounce-save through putProject; the SSE 'updated' event fires
// the iframe reload, so the preview reflects the change without manual nudging.

import { api } from "../api";
import { store } from "../store";

const SAVE_DEBOUNCE_MS = 250;

export function renderThemePanel(host: HTMLElement) {
  let saveTimer: number | null = null;

  function paint() {
    if (!store.project) {
      host.innerHTML = `<div class="empty">open or create a project first</div>`;
      return;
    }
    const t = store.project.theme || {};
    const vars = t.css_vars || {};
    const ov = store.project.overlays || {};
    const plat = (ov.plat?.matrix ?? [1, 0, 0, 1, 0, 0]) as number[];
    const topo = (ov.topo?.matrix ?? [1, 0, 0, 1, 0, 0]) as number[];
    const h1Svg = store.project.assets?.h1_svg ?? "";

    host.innerHTML = `
      <h2>Theme &amp; overlays</h2>

      <h3>Header</h3>
      <div class="field">
        <label>H1 logo (SVG) <span class="muted">used for the runtime header title</span></label>
        <button id="btn-pick-h1" class="path-button" type="button">
          <span class="folder-icon">🖼️</span>
          <span class="path-text">${h1Svg ? escapeAttr(h1Svg) : "(none — click to choose an SVG)"}</span>
        </button>
        <div class="row" style="margin-top: 4px;">
          <button class="btn" id="btn-clear-h1" type="button" ${h1Svg ? "" : "disabled"}>Clear</button>
        </div>
      </div>

      <h3>CSS variables</h3>
      <div class="grid-2">
        <div class="field">
          <label>--glow-color</label>
          <input type="color" data-var="--glow-color" value="${escapeAttr(asHexColor(vars["--glow-color"]))}" />
        </div>
        <div class="field">
          <label>--glow-opacity</label>
          <input type="number" min="0" max="1" step="0.05" data-var="--glow-opacity" value="${asNum(vars["--glow-opacity"], 1)}" />
        </div>
        <div class="field">
          <label>--builder-gap (px)</label>
          <input type="number" min="0" step="1" data-var="--builder-gap" value="${asNum(vars["--builder-gap"], 2)}" />
        </div>
        <div class="field">
          <label>--builder-band (px)</label>
          <input type="number" min="0" step="1" data-var="--builder-band" value="${asNum(vars["--builder-band"], 3)}" />
        </div>
      </div>

      <h3>Plat overlay (PNG)</h3>
      <p class="muted">SVG matrix(a,b,c,d,e,f) for aligning the plat PNG to map coordinates. Identity = no transform.</p>
      ${renderMatrixGrid("plat", plat)}

      <h3>Topo overlay (SVG)</h3>
      <p class="muted">Same shape as the plat matrix, applied to the topo SVG layer.</p>
      ${renderMatrixGrid("topo", topo)}

      <div class="row">
        <button class="btn" id="btn-reset-plat">Reset plat to identity</button>
        <button class="btn" id="btn-reset-topo">Reset topo to identity</button>
      </div>
    `;
    wireUp();
  }

  function renderMatrixGrid(kind: "plat" | "topo", m: number[]): string {
    return `
      <div class="grid-4">
        ${matrixField(kind, "sx", m[0] ?? 1)}
        ${matrixField(kind, "sy", m[3] ?? 1)}
        ${matrixField(kind, "tx", m[4] ?? 0)}
        ${matrixField(kind, "ty", m[5] ?? 0)}
      </div>`;
  }

  function matrixField(kind: "plat" | "topo", axis: "sx" | "sy" | "tx" | "ty", v: number): string {
    return `
      <div class="field">
        <label>${axis}</label>
        <input type="number" step="any" data-overlay="${kind}" data-axis="${axis}" value="${v}" />
      </div>`;
  }

  function wireUp() {
    if (!store.project) return;

    host.querySelectorAll<HTMLInputElement>("input[data-var]").forEach(input => {
      input.addEventListener("input", () => {
        const name = input.dataset.var!;
        const val = input.type === "number" ? toNum(input.value) : input.value;
        ensureTheme().css_vars[name] = val;
        store.markDirty();
        scheduleSave();
      });
    });

    host.querySelectorAll<HTMLInputElement>("input[data-overlay]").forEach(input => {
      input.addEventListener("input", () => {
        const kind = input.dataset.overlay as "plat" | "topo";
        const axis = input.dataset.axis as "sx" | "sy" | "tx" | "ty";
        const idx = axis === "sx" ? 0 : axis === "sy" ? 3 : axis === "tx" ? 4 : 5;
        ensureMatrix(kind)[idx] = toNum(input.value);
        store.markDirty();
        scheduleSave();
      });
    });

    host.querySelector("#btn-pick-h1")?.addEventListener("click", async () => {
      try {
        const r = await api.pickFile(
          store.project!.assets?.h1_svg || undefined,
          "Choose H1 logo (SVG)",
          ["public.svg-image"],
        );
        if (r.cancelled || !r.path) return;
        ensureAssets().h1_svg = r.path;
        store.markDirty();
        scheduleSave();
        paint();
      } catch (e: any) {
        alert(`pick failed: ${e.message}`);
      }
    });

    host.querySelector("#btn-clear-h1")?.addEventListener("click", () => {
      const a = ensureAssets();
      if (!a.h1_svg) return;
      a.h1_svg = null;
      store.markDirty();
      scheduleSave();
      paint();
    });

    host.querySelector("#btn-reset-plat")?.addEventListener("click", () => {
      ensureMatrix("plat").splice(0, 6, 1, 0, 0, 1, 0, 0);
      store.markDirty();
      scheduleSave();
      paint();
    });
    host.querySelector("#btn-reset-topo")?.addEventListener("click", () => {
      ensureMatrix("topo").splice(0, 6, 1, 0, 0, 1, 0, 0);
      store.markDirty();
      scheduleSave();
      paint();
    });
  }

  function ensureTheme(): { css_vars: Record<string, any> } {
    const p = store.project!;
    if (!p.theme) p.theme = { css_vars: {} };
    if (!p.theme.css_vars) p.theme.css_vars = {};
    return p.theme;
  }

  function ensureAssets(): { h1_svg?: string | null; [k: string]: any } {
    const p = store.project!;
    if (!p.assets) p.assets = {};
    return p.assets;
  }

  function ensureMatrix(kind: "plat" | "topo"): number[] {
    const p = store.project!;
    if (!p.overlays) p.overlays = { plat: { matrix: [1, 0, 0, 1, 0, 0], anchor_points: [] }, topo: { matrix: [1, 0, 0, 1, 0, 0], anchor_points: [] } };
    if (!p.overlays[kind]) p.overlays[kind] = { matrix: [1, 0, 0, 1, 0, 0], anchor_points: [] };
    if (!Array.isArray(p.overlays[kind].matrix)) p.overlays[kind].matrix = [1, 0, 0, 1, 0, 0];
    return p.overlays[kind].matrix as number[];
  }

  function scheduleSave() {
    if (saveTimer != null) window.clearTimeout(saveTimer);
    saveTimer = window.setTimeout(async () => {
      saveTimer = null;
      if (!store.pid || !store.project) return;
      try {
        await api.putProject(store.pid, store.project);
        store.markClean();
      } catch (e: any) {
        console.warn("theme save failed", e);
      }
    }, SAVE_DEBOUNCE_MS);
  }

  paint();
  store.subscribe(paint);
}


function escapeAttr(s: string): string {
  return s.replace(/"/g, "&quot;");
}

function toNum(s: string): number {
  const n = parseFloat(s);
  return Number.isFinite(n) ? n : 0;
}

function asNum(v: unknown, fallback: number): number {
  if (typeof v === "number" && Number.isFinite(v)) return v;
  if (typeof v === "string") {
    const n = parseFloat(v);
    if (Number.isFinite(n)) return n;
  }
  return fallback;
}

function asHexColor(v: unknown): string {
  if (typeof v === "string" && /^#[0-9a-fA-F]{6}$/.test(v)) return v;
  return "#6a8a52";  // matches runtime default
}
