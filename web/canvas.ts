// Visual shape canvas: renders every project.shape as an SVG element.
// - Inactive shapes: semi-transparent outline
// - Active shapes: runtime CSS classes apply
// - Selected shapes: glow filter
// Click selects (replace); cmd/ctrl-click toggles; shift-click adds.

import type { Shape } from "./api";
import { store } from "./store";

const SVG_NS = "http://www.w3.org/2000/svg";

// Selection-glow targets, in viewport pixels — kept constant at any zoom by
// rewriting feMorphology.radius and feGaussianBlur.stdDeviation to user units
// whenever the viewBox changes. Settings panel can override --select-glow.
function readGlowPx(): { dilate: number; blur: number; color: string } {
  const cs = getComputedStyle(document.documentElement);
  const blur = Number(cs.getPropertyValue("--select-glow").trim()) || 10;
  const color = cs.getPropertyValue("--select-color").trim() || "#ff6a00";
  return { dilate: 3, blur, color };
}

const ATTR_KEYS_FROM_GEOM = [
  "points", "d", "transform",
  "x", "y", "width", "height",
  "cx", "cy", "r", "rx", "ry",
  "x1", "y1", "x2", "y2",
];

interface VB { x: number; y: number; w: number; h: number; }

export class ShapeCanvas {
  host: HTMLElement;
  svg!: SVGSVGElement;
  emptyEl!: HTMLDivElement;
  resetBtn!: HTMLButtonElement;
  fitBtn!: HTMLButtonElement;

  // Pan/zoom: vb is the *current* viewBox, mutated by user input.
  // projectVbKey tracks the source viewBox so we re-fit when the project changes.
  private vb: VB | null = null;
  private projectVbKey = "";

  // Pan state
  private isPanning = false;
  private panStart: { cx: number; cy: number; vbX: number; vbY: number } | null = null;
  private dragMoved = false;

  constructor(host: HTMLElement) {
    this.host = host;
    this.host.innerHTML = "";
    this.host.classList.add("shape-canvas-host");

    this.svg = document.createElementNS(SVG_NS, "svg");
    this.svg.setAttribute("id", "shape-canvas");
    this.svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
    this.host.appendChild(this.svg);

    this.emptyEl = document.createElement("div");
    this.emptyEl.className = "canvas-empty";
    this.emptyEl.textContent = "Open a project to see its shapes here.";
    this.host.appendChild(this.emptyEl);

    this.resetBtn = document.createElement("button");
    this.resetBtn.className = "canvas-reset";
    this.resetBtn.textContent = "Reset view";
    this.resetBtn.title = "Reset pan + zoom to saved viewBox (also: double-click empty area)";
    this.resetBtn.addEventListener("click", () => this.resetView());
    this.host.appendChild(this.resetBtn);

    this.fitBtn = document.createElement("button");
    this.fitBtn.className = "canvas-fit";
    this.fitBtn.textContent = "Fit to shapes";
    this.fitBtn.title = "Zoom and pan to encompass all shapes";
    this.fitBtn.addEventListener("click", () => this.fitToShapes());
    this.host.appendChild(this.fitBtn);

    this.svg.addEventListener("click", e => this.onClick(e));
    this.svg.addEventListener("dblclick", e => this.onDblClick(e));
    this.svg.addEventListener("mousedown", e => this.onMouseDown(e));
    window.addEventListener("mousemove", e => this.onMouseMove(e));
    window.addEventListener("mouseup", e => this.onMouseUp(e));
    window.addEventListener("resize", () => this.updateGlowFilter());
    this.svg.addEventListener("wheel", e => this.onWheel(e), { passive: false });

    store.subscribe(() => this.paint());
    this.paint();
  }

  resetView() {
    if (!store.project) return;
    const vb = store.project.viewBox;
    this.vb = { x: vb.x, y: vb.y, w: vb.w, h: vb.h };
    this.applyVB();
  }

  fitToShapes() {
    if (!store.project || !store.project.shapes.length) return;
    const els = this.svg.querySelectorAll<SVGGraphicsElement>("[data-shape-id]");
    if (!els.length) return;
    let minx = Infinity, miny = Infinity, maxx = -Infinity, maxy = -Infinity;
    for (const el of els) {
      let bb: DOMRect;
      try { bb = el.getBBox(); } catch { continue; }
      if (bb.width === 0 && bb.height === 0 && bb.x === 0 && bb.y === 0) continue;
      minx = Math.min(minx, bb.x);
      miny = Math.min(miny, bb.y);
      maxx = Math.max(maxx, bb.x + bb.width);
      maxy = Math.max(maxy, bb.y + bb.height);
    }
    if (!isFinite(minx)) return;
    const w = maxx - minx, h = maxy - miny;
    const pad = Math.max(w, h, 1) * 0.03;
    this.vb = { x: minx - pad, y: miny - pad, w: w + 2 * pad, h: h + 2 * pad };
    this.applyVB();
  }

  paint() {
    const project = store.project;
    if (!project || !project.shapes.length) {
      this.svg.style.display = "none";
      this.emptyEl.style.display = "flex";
      this.resetBtn.style.display = "none";
      this.fitBtn.style.display = "none";
      this.emptyEl.textContent = !project
        ? "Open a project to see its shapes here."
        : "No shapes yet — upload an SVG in the panel on the left.";
      return;
    }
    this.svg.style.display = "";
    this.emptyEl.style.display = "none";
    this.resetBtn.style.display = "";
    this.fitBtn.style.display = "";

    const projVb = project.viewBox;
    const key = `${projVb.x},${projVb.y},${projVb.w},${projVb.h}`;
    if (key !== this.projectVbKey) {
      this.projectVbKey = key;
      this.vb = { x: projVb.x, y: projVb.y, w: projVb.w, h: projVb.h };
    }
    this.applyVB();

    while (this.svg.firstChild) this.svg.removeChild(this.svg.firstChild);

    // Filter defs — bright orange selection glow (triple-stacked for prominence).
    // Radius/stdDeviation are placeholders; updateGlowFilter() rewrites them to
    // user units sized for GLOW_DILATE_PX / GLOW_BLUR_PX viewport pixels.
    // Generous filter region so the rewritten blur isn't clipped at low zooms.
    const defs = document.createElementNS(SVG_NS, "defs");
    defs.innerHTML = `
      <filter id="canvas-select-glow" x="-300%" y="-300%" width="700%" height="700%">
        <feMorphology in="SourceAlpha" operator="dilate" radius="3" result="dilated"/>
        <feGaussianBlur in="dilated" stdDeviation="10" result="blur"/>
        <feFlood flood-color="#ff6a00" flood-opacity="1" result="orange"/>
        <feComposite in="orange" in2="blur" operator="in" result="glow"/>
        <feMerge>
          <feMergeNode in="glow"/>
          <feMergeNode in="glow"/>
          <feMergeNode in="glow"/>
          <feMergeNode in="SourceGraphic"/>
        </feMerge>
      </filter>
    `;
    this.svg.appendChild(defs);
    this.updateGlowFilter();

    // Render order: emit inactive first (back), active in-between, selected on top.
    // Within each tier, lots last so they're visually dominant.
    const ordered = orderForRender(project.shapes, store.selection);
    for (const shape of ordered) {
      const el = renderShape(shape, store.selection.has(shape.id));
      if (el) this.svg.appendChild(el);
    }
  }

  private onClick(e: MouseEvent) {
    // Suppress click that came from a pan drag
    if (this.dragMoved) return;

    const target = e.target as Element;
    const idEl = target.closest("[data-shape-id]");
    const id = idEl?.getAttribute("data-shape-id");

    if (!id) {
      if (!e.shiftKey && !e.metaKey && !e.ctrlKey) store.clearSelection();
      return;
    }

    if (e.metaKey || e.ctrlKey) {
      store.toggleSelection(id);
    } else if (e.shiftKey) {
      store.addToSelection(id);
    } else {
      store.replaceSelection([id]);
    }
  }

  private onDblClick(e: MouseEvent) {
    const target = e.target as Element;
    if (target.closest("[data-shape-id]")) return; // ignore on shapes
    this.resetView();
  }

  private onMouseDown(e: MouseEvent) {
    if (e.button !== 0) return;
    if (!this.vb) return;
    if (e.shiftKey) e.preventDefault(); // avoid text selection
    this.isPanning = true;
    this.dragMoved = false;
    this.panStart = {
      cx: e.clientX, cy: e.clientY,
      vbX: this.vb.x, vbY: this.vb.y,
    };
  }

  private onMouseMove(e: MouseEvent) {
    if (!this.isPanning || !this.panStart || !this.vb) return;
    const dx = e.clientX - this.panStart.cx;
    const dy = e.clientY - this.panStart.cy;
    if (!this.dragMoved && Math.abs(dx) + Math.abs(dy) > 4) {
      this.dragMoved = true;
      this.host.classList.add("panning");
    }
    if (!this.dragMoved) return;
    const s = this.pixelsToSvgScale();
    this.vb.x = this.panStart.vbX - dx * s;
    this.vb.y = this.panStart.vbY - dy * s;
    this.applyVB();
  }

  private onMouseUp(_e: MouseEvent) {
    if (this.isPanning) {
      this.isPanning = false;
      this.host.classList.remove("panning");
    }
  }

  private onWheel(e: WheelEvent) {
    e.preventDefault();
    if (!this.vb) return;
    // deltaY < 0 = scroll up = zoom in
    const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
    const { x: sx, y: sy } = this.clientToSvg(e.clientX, e.clientY);
    this.vb = {
      x: sx - (sx - this.vb.x) / factor,
      y: sy - (sy - this.vb.y) / factor,
      w: this.vb.w / factor,
      h: this.vb.h / factor,
    };
    this.applyVB();
  }

  private applyVB() {
    if (!this.vb) return;
    this.svg.setAttribute("viewBox", `${this.vb.x} ${this.vb.y} ${this.vb.w} ${this.vb.h}`);
    this.updateGlowFilter();
  }

  private updateGlowFilter() {
    const morph = this.svg.querySelector("#canvas-select-glow feMorphology");
    const blur = this.svg.querySelector("#canvas-select-glow feGaussianBlur");
    const flood = this.svg.querySelector("#canvas-select-glow feFlood");
    if (!morph || !blur) return;
    const s = this.pixelsToSvgScale();
    if (!isFinite(s) || s <= 0) return;
    const g = readGlowPx();
    morph.setAttribute("radius", String(g.dilate * s));
    blur.setAttribute("stdDeviation", String(g.blur * s));
    if (flood) flood.setAttribute("flood-color", g.color);
  }

  /** Public hook so the settings modal can refresh selection glow on change. */
  refreshGlow() { this.updateGlowFilter(); }

  /** SVG units per displayed pixel under preserveAspectRatio="xMidYMid meet". */
  private pixelsToSvgScale(): number {
    if (!this.vb) return 1;
    const rect = this.svg.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return 1;
    return Math.max(this.vb.w / rect.width, this.vb.h / rect.height);
  }

  private clientToSvg(clientX: number, clientY: number): { x: number; y: number } {
    const ctm = this.svg.getScreenCTM();
    if (!ctm) return { x: 0, y: 0 };
    const pt = (this.svg as any).createSVGPoint();
    pt.x = clientX;
    pt.y = clientY;
    const t = pt.matrixTransform(ctm.inverse());
    return { x: t.x, y: t.y };
  }
}


function orderForRender(shapes: Shape[], selection: Set<string>): Shape[] {
  const inactive: Shape[] = [];
  const active: Shape[] = [];
  const selected: Shape[] = [];
  for (const s of shapes) {
    const isActive = s.enabled && !!s.class;
    if (selection.has(s.id)) selected.push(s);
    else if (isActive) active.push(s);
    else inactive.push(s);
  }
  // Within active, sort lots last so labels above
  active.sort((a, b) => Number(a.class === "lot") - Number(b.class === "lot"));
  return [...inactive, ...active, ...selected];
}


function renderShape(shape: Shape, isSelected: boolean): SVGElement | null {
  if (!shape.geometry) return null;

  const tag = SVG_TAGS.has(shape.type) ? shape.type : "g";
  const el = document.createElementNS(SVG_NS, tag);
  el.setAttribute("data-shape-id", shape.id);

  const isActive = shape.enabled && !!shape.class;

  // Class composition: runtime class for active, "inactive" for the rest.
  const classes: string[] = [];
  if (isActive && shape.class) {
    classes.push(shape.class);
    if (shape.class === "lot" && shape.lot_id) {
      el.setAttribute("data-lot", shape.lot_id);
      el.setAttribute("data-lot-id", shape.lot_id);
    }
  } else {
    classes.push("canvas-inactive");
  }
  if (isSelected) classes.push("canvas-selected");
  el.setAttribute("class", classes.join(" "));

  // Geometry attrs
  const g = shape.geometry || {};
  for (const attr of ATTR_KEYS_FROM_GEOM) {
    const v = (g as any)[attr];
    if (v !== undefined && v !== null && v !== "") {
      el.setAttribute(attr, String(v));
    }
  }
  if (shape.transform) el.setAttribute("transform", shape.transform);

  // Text content
  if (shape.type === "text" && shape.label) {
    el.textContent = shape.label;
  }

  // Extra attrs (data-*, aria-*, etc.)
  for (const [k, v] of Object.entries(shape.extra_attrs || {})) {
    if (!el.hasAttribute(k)) el.setAttribute(k, String(v));
  }

  return el;
}


const SVG_TAGS = new Set([
  "polygon", "polyline", "path", "rect", "circle", "ellipse", "line", "text",
]);
