// Visual shape canvas: renders every project.shape as an SVG element.
// - Inactive shapes: semi-transparent outline
// - Active shapes: runtime CSS classes apply
// - Selected shapes: glow filter
// Click selects (replace); cmd/ctrl-click toggles; shift-click adds.

import { api, type PolygonizeFace, type Shape } from "./api";
import { store } from "./store";

interface DrawingState {
  lotId: string;
  vertices: [number, number][];   // SVG coords (matches project viewBox/survey-flipped space)
  mousePos: [number, number] | null;
  snapTo: [number, number] | null;
}

interface ShapeBuilderState {
  faces: PolygonizeFace[];
  nodes: [number, number][];
  selectedFaceIds: Set<string>;
  hoveredFaceId: string | null;
  pendingLotId?: string;
  scopeBbox?: [number, number, number, number];
  extendTolerance: number;
  snapTolerance: number;
  committing: boolean;
}

// Snap radius in screen pixels. Converts to SVG units via pixelsToSvgScale.
const SNAP_PX = 12;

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

  // Close-lot draw tool. When non-null, click adds a vertex instead of selecting.
  private drawing: DrawingState | null = null;
  // Shape Builder mode. When non-null, click toggles polygonized faces.
  private builder: ShapeBuilderState | null = null;
  private hud: HTMLDivElement | null = null;
  private markerMenu: HTMLDivElement | null = null;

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
    window.addEventListener("keydown", e => this.onKeyDown(e));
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
    const hasPending = !!project?.pending_lots?.length;
    if (!project || (!project.shapes.length && !hasPending)) {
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
      // Project changed — dismiss any per-marker UI from the previous project.
      this.hideMarkerMenu();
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

    // Pending-lot markers sit on top of every shape so they're always visible.
    // Each marker is a red circle + a label; clicking the marker enters
    // draw-polygon mode for that lot id.
    const pending = project.pending_lots || [];
    if (pending.length) {
      const layer = document.createElementNS(SVG_NS, "g");
      layer.setAttribute("class", "pending-lot-layer");
      const r = Math.max(this.vb!.w, this.vb!.h) * 0.005;  // ~0.5% of viewBox
      for (const p of pending) {
        // Skip the marker for the lot currently being drawn so the user
        // can place vertices over its position without re-triggering it.
        if (this.drawing?.lotId === p.lot_id) continue;
        const dot = document.createElementNS(SVG_NS, "circle");
        dot.setAttribute("cx", String(p.x));
        dot.setAttribute("cy", String(p.y));
        dot.setAttribute("r", String(r));
        dot.setAttribute("fill", "#e23a3a");
        dot.setAttribute("stroke", "#7a0000");
        dot.setAttribute("stroke-width", String(r * 0.25));
        dot.setAttribute("fill-opacity", "0.85");
        dot.setAttribute("data-pending-lot", p.lot_id);
        dot.style.cursor = "crosshair";
        const title = document.createElementNS(SVG_NS, "title");
        title.textContent = `${p.lot_id} — click to draw this lot's polygon`;
        dot.appendChild(title);
        layer.appendChild(dot);

        const text = document.createElementNS(SVG_NS, "text");
        text.setAttribute("x", String(p.x + r * 1.6));
        text.setAttribute("y", String(p.y + r * 0.6));
        text.setAttribute("font-size", String(r * 2.2));
        text.setAttribute("font-family", "system-ui, sans-serif");
        text.setAttribute("fill", "#7a0000");
        text.setAttribute("font-weight", "600");
        text.setAttribute("pointer-events", "none");
        text.textContent = p.lot_id;
        layer.appendChild(text);
      }
      this.svg.appendChild(layer);
    }

    // Drawing overlay (active when the close-lot tool is engaged).
    if (this.drawing) {
      this.svg.appendChild(this.renderDrawingOverlay());
    }

    // Shape Builder overlay (active when polygonized faces are on screen).
    if (this.builder) {
      this.svg.appendChild(this.renderShapeBuilderOverlay());
    }
  }

  private renderShapeBuilderOverlay(): SVGElement {
    const b = this.builder!;
    const layer = document.createElementNS(SVG_NS, "g");
    layer.setAttribute("class", "shapebuilder-layer");

    // Faces: light gray fill by default, blue on hover, green when selected.
    for (const face of b.faces) {
      const selected = b.selectedFaceIds.has(face.id);
      const hovered = b.hoveredFaceId === face.id;
      const poly = document.createElementNS(SVG_NS, "polygon");
      poly.setAttribute("points", face.polygon.map(p => `${p[0]},${p[1]}`).join(" "));
      poly.setAttribute("data-face-id", face.id);
      const cls = ["sb-face"];
      if (selected) cls.push("selected");
      if (hovered) cls.push("hovered");
      poly.setAttribute("class", cls.join(" "));
      poly.style.cursor = "pointer";
      layer.appendChild(poly);
    }

    // Intersection nodes — tiny dots, no pointer events.
    const r = Math.max(this.vb!.w, this.vb!.h) * 0.0015;
    if (b.nodes.length && b.nodes.length < 2000) {  // cap to avoid pathological renders
      for (const [nx, ny] of b.nodes) {
        const dot = document.createElementNS(SVG_NS, "circle");
        dot.setAttribute("cx", String(nx));
        dot.setAttribute("cy", String(ny));
        dot.setAttribute("r", String(r));
        dot.setAttribute("class", "sb-node");
        dot.setAttribute("pointer-events", "none");
        layer.appendChild(dot);
      }
    }
    return layer;
  }

  private renderDrawingOverlay(): SVGElement {
    const d = this.drawing!;
    const layer = document.createElementNS(SVG_NS, "g");
    layer.setAttribute("class", "drawing-layer");
    layer.setAttribute("pointer-events", "none");
    const r = Math.max(this.vb!.w, this.vb!.h) * 0.004;
    const strokeW = r * 0.35;

    // Solid polyline through committed vertices
    if (d.vertices.length >= 2) {
      const pl = document.createElementNS(SVG_NS, "polyline");
      pl.setAttribute("points", d.vertices.map(v => `${v[0]},${v[1]}`).join(" "));
      pl.setAttribute("fill", "none");
      pl.setAttribute("stroke", "#1565d8");
      pl.setAttribute("stroke-width", String(strokeW));
      pl.setAttribute("stroke-linejoin", "round");
      layer.appendChild(pl);
    }

    // Dashed preview from last vertex to cursor (or snap target)
    if (d.vertices.length >= 1 && (d.snapTo || d.mousePos)) {
      const last = d.vertices[d.vertices.length - 1];
      const tgt = d.snapTo || d.mousePos!;
      const preview = document.createElementNS(SVG_NS, "line");
      preview.setAttribute("x1", String(last[0]));
      preview.setAttribute("y1", String(last[1]));
      preview.setAttribute("x2", String(tgt[0]));
      preview.setAttribute("y2", String(tgt[1]));
      preview.setAttribute("stroke", "#1565d8");
      preview.setAttribute("stroke-width", String(strokeW * 0.7));
      preview.setAttribute("stroke-dasharray", `${r},${r * 0.7}`);
      layer.appendChild(preview);

      // Closing preview: dashed line back to first vertex when ≥2 committed
      if (d.vertices.length >= 2) {
        const first = d.vertices[0];
        const close = document.createElementNS(SVG_NS, "line");
        close.setAttribute("x1", String(tgt[0]));
        close.setAttribute("y1", String(tgt[1]));
        close.setAttribute("x2", String(first[0]));
        close.setAttribute("y2", String(first[1]));
        close.setAttribute("stroke", "#1565d8");
        close.setAttribute("stroke-width", String(strokeW * 0.4));
        close.setAttribute("stroke-dasharray", `${r * 0.5},${r * 0.6}`);
        close.setAttribute("opacity", "0.6");
        layer.appendChild(close);
      }
    }

    // Committed vertex dots
    for (const [x, y] of d.vertices) {
      const dot = document.createElementNS(SVG_NS, "circle");
      dot.setAttribute("cx", String(x));
      dot.setAttribute("cy", String(y));
      dot.setAttribute("r", String(r * 0.6));
      dot.setAttribute("fill", "#1565d8");
      layer.appendChild(dot);
    }

    // First vertex emphasised so the user knows where to close
    if (d.vertices.length) {
      const [fx, fy] = d.vertices[0];
      const ring = document.createElementNS(SVG_NS, "circle");
      ring.setAttribute("cx", String(fx));
      ring.setAttribute("cy", String(fy));
      ring.setAttribute("r", String(r * 1.1));
      ring.setAttribute("fill", "none");
      ring.setAttribute("stroke", "#1565d8");
      ring.setAttribute("stroke-width", String(strokeW * 0.4));
      layer.appendChild(ring);
    }

    // Snap target highlight (yellow ring)
    if (d.snapTo) {
      const ring = document.createElementNS(SVG_NS, "circle");
      ring.setAttribute("cx", String(d.snapTo[0]));
      ring.setAttribute("cy", String(d.snapTo[1]));
      ring.setAttribute("r", String(r * 1.6));
      ring.setAttribute("fill", "none");
      ring.setAttribute("stroke", "#f5a300");
      ring.setAttribute("stroke-width", String(strokeW * 0.6));
      layer.appendChild(ring);
    }

    return layer;
  }

  private onClick(e: MouseEvent) {
    // Suppress click that came from a pan drag
    if (this.dragMoved) return;

    // Shape Builder mode: clicks toggle face inclusion, nothing else.
    if (this.builder) {
      const target = e.target as Element;
      const faceId = target.getAttribute("data-face-id");
      if (faceId) {
        if (this.builder.selectedFaceIds.has(faceId)) {
          this.builder.selectedFaceIds.delete(faceId);
        } else {
          this.builder.selectedFaceIds.add(faceId);
        }
        this.updateHud();
        this.paint();
      }
      return;
    }

    // While drawing: every click in the canvas adds a vertex (or finishes
    // by clicking the first vertex's ring).
    if (this.drawing) {
      const pt = this.clientToSvg(e.clientX, e.clientY);
      const snap = this.findSnap(pt);
      const v: [number, number] = snap ?? [pt.x, pt.y];
      // Click-on-first-vertex closes the polygon
      if (this.drawing.vertices.length >= 3) {
        const first = this.drawing.vertices[0];
        const dx = v[0] - first[0], dy = v[1] - first[1];
        const s = this.pixelsToSvgScale();
        if (Math.hypot(dx, dy) < SNAP_PX * s) {
          this.finishDrawing();
          return;
        }
      }
      this.drawing.vertices.push(v);
      this.drawing.snapTo = null;
      this.updateHud();
      this.paint();
      return;
    }

    const target = e.target as Element;

    // Pending-lot marker clicked → show a chooser (draw vertices vs build).
    const pendingId = target.getAttribute("data-pending-lot");
    if (pendingId) {
      this.showMarkerMenu(pendingId, e.clientX, e.clientY);
      return;
    }

    // Any other click dismisses the marker menu (unless the click is inside
    // the menu itself, in which case its own listener will handle it and
    // call hideMarkerMenu via the action handler).
    if (!target.closest(".marker-menu")) {
      this.hideMarkerMenu();
    }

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
    // Don't start panning while the draw tool is active — clicks place vertices.
    if (this.drawing) return;
    if (e.shiftKey) e.preventDefault(); // avoid text selection
    this.isPanning = true;
    this.dragMoved = false;
    this.panStart = {
      cx: e.clientX, cy: e.clientY,
      vbX: this.vb.x, vbY: this.vb.y,
    };
  }

  private onMouseMove(e: MouseEvent) {
    // Shape Builder mode: track hovered face for highlight feedback.
    if (this.builder && !this.isPanning) {
      const target = e.target as Element;
      const faceId = target.getAttribute?.("data-face-id") ?? null;
      if (faceId !== this.builder.hoveredFaceId) {
        this.builder.hoveredFaceId = faceId;
        this.paint();
      }
    }

    // Drawing tool: track cursor + snap target, repaint to redraw the
    // dashed preview line. (Cheap because paint just rewrites the overlay.)
    if (this.drawing && this.vb) {
      const pt = this.clientToSvg(e.clientX, e.clientY);
      this.drawing.mousePos = [pt.x, pt.y];
      this.drawing.snapTo = this.findSnap(pt);
      this.paint();
      return;
    }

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

  // ──────────────────────────────────────────────────────────────────
  // Close-lot draw tool
  // ──────────────────────────────────────────────────────────────────

  private startDrawing(lotId: string) {
    this.drawing = { lotId, vertices: [], mousePos: null, snapTo: null };
    this.host.classList.add("drawing-mode");
    this.showHud();
    this.paint();
  }

  private cancelDrawing() {
    if (!this.drawing) return;
    this.drawing = null;
    this.host.classList.remove("drawing-mode");
    this.hideHud();
    this.paint();
  }

  private async finishDrawing() {
    const d = this.drawing;
    if (!d || d.vertices.length < 3 || !store.project || !store.pid) return;
    const project = store.project;
    const lotId = d.lotId;

    const pointsStr = d.vertices.map(([x, y]) => `${x.toFixed(3)},${y.toFixed(3)}`).join(" ");
    const safeId = lotId.replace(/[^A-Za-z0-9._-]+/g, "_");
    const newShape: Shape = {
      id: `lot-${safeId}`,
      type: "polygon",
      geometry: { points: pointsStr },
      enabled: true,
      source_id: null,
      source_layer: "manual-draw",
      class: "lot",
      lot_id: lotId,
      label: null,
      transform: null,
      extra_attrs: {},
    };
    // Replace any existing shape with the same id (e.g. user is redrawing)
    project.shapes = project.shapes.filter(s => s.id !== newShape.id);
    project.shapes.push(newShape);

    if (!project.lots.find(l => l.lot_id === lotId)) {
      project.lots.push({
        lot_id: lotId,
        lot_number: /^\d+$/.test(lotId) ? lotId : "",
        acres: "",
        status: "available",
        builder_ref: null,
        label_offset: { dx: 0, dy: 0 },
      });
    }
    project.pending_lots = (project.pending_lots || []).filter(p => p.lot_id !== lotId);

    this.cancelDrawing();
    store.markDirty();
    store.notify();
    try {
      await api.putProject(store.pid, project);
      store.markClean();
    } catch (err) {
      console.error("save failed", err);
    }
  }

  private findSnap(pt: { x: number; y: number }): [number, number] | null {
    if (!store.project) return null;
    const tolSvg = SNAP_PX * this.pixelsToSvgScale();
    const tol2 = tolSvg * tolSvg;
    let best: [number, number] | null = null;
    let bestD = tol2 + 1;
    for (const s of store.project.shapes) {
      const pts = parseShapePoints(s);
      for (const [vx, vy] of pts) {
        const d2 = (vx - pt.x) ** 2 + (vy - pt.y) ** 2;
        if (d2 < bestD) {
          bestD = d2;
          best = [vx, vy];
        }
      }
    }
    return best;
  }

  private showHud() {
    if (!this.hud) {
      this.hud = document.createElement("div");
      this.hud.className = "canvas-hud";
      this.host.appendChild(this.hud);
    }
    this.updateHud();
    this.hud.style.display = "";
  }

  private hideHud() {
    if (this.hud) this.hud.style.display = "none";
  }

  private updateHud() {
    if (!this.hud) return;
    if (this.builder) {
      const b = this.builder;
      const lotLabel = b.pendingLotId ? `lot <b>${escapeHtml(b.pendingLotId)}</b>` : "new lot";
      const n = b.selectedFaceIds.size;
      const status = b.committing ? " · saving…" : "";
      this.hud.innerHTML =
        `Shape Builder — ${lotLabel} (${b.faces.length} face${b.faces.length === 1 ? "" : "s"}, ` +
        `${n} selected) · click a face to include · <kbd>Enter</kbd> commit · ` +
        `<kbd>Esc</kbd> cancel${status}`;
      return;
    }
    if (this.drawing) {
      const n = this.drawing.vertices.length;
      const next = n === 0 ? "click to place first vertex" :
                   n < 3 ? "click to place next vertex" :
                   "click to add vertex, or click first vertex / press Enter to close";
      this.hud.innerHTML =
        `Drawing lot <b>${escapeHtml(this.drawing.lotId)}</b> ` +
        `(${n} vertex${n === 1 ? "" : "es"}) — ${next}. ` +
        `<kbd>Esc</kbd> cancel · <kbd>Backspace</kbd> undo`;
    }
  }

  private onKeyDown(e: KeyboardEvent) {
    if (this.markerMenu && e.key === "Escape") {
      e.preventDefault();
      this.hideMarkerMenu();
      return;
    }
    if (this.builder) {
      if (e.key === "Escape") {
        e.preventDefault();
        this.exitShapeBuilder();
      } else if (e.key === "Enter") {
        e.preventDefault();
        void this.commitShapeBuilder();
      }
      return;
    }
    if (!this.drawing) return;
    if (e.key === "Escape") {
      e.preventDefault();
      this.cancelDrawing();
    } else if (e.key === "Enter") {
      e.preventDefault();
      this.finishDrawing();
    } else if (e.key === "Backspace") {
      e.preventDefault();
      this.drawing.vertices.pop();
      this.updateHud();
      this.paint();
    }
  }

  // ──────────────────────────────────────────────────────────────────
  // Pending-lot marker menu
  // ──────────────────────────────────────────────────────────────────

  private showMarkerMenu(lotId: string, clientX: number, clientY: number) {
    this.hideMarkerMenu();
    const hostRect = this.host.getBoundingClientRect();
    const menu = document.createElement("div");
    menu.className = "marker-menu";
    menu.style.left = `${clientX - hostRect.left + 8}px`;
    menu.style.top = `${clientY - hostRect.top + 8}px`;
    menu.innerHTML = `
      <div class="marker-menu-title">Lot <b>${escapeHtml(lotId)}</b></div>
      <button class="btn" data-act="builder">Build from lines</button>
      <button class="btn" data-act="draw">Draw vertices</button>
    `;
    menu.addEventListener("click", e => {
      const act = (e.target as HTMLElement).getAttribute("data-act");
      if (!act) return;
      this.hideMarkerMenu();
      if (act === "draw") {
        this.startDrawing(lotId);
      } else if (act === "builder") {
        void this.enterShapeBuilderFromMarker(lotId);
      }
    });
    this.host.appendChild(menu);
    this.markerMenu = menu;
  }

  private hideMarkerMenu() {
    if (this.markerMenu) {
      this.markerMenu.remove();
      this.markerMenu = null;
    }
  }

  private async enterShapeBuilderFromMarker(lotId: string) {
    if (!store.project) return;
    const pending = (store.project.pending_lots || []).find(p => p.lot_id === lotId);
    if (!pending) return;
    // Scope to a bbox around the marker: ~8% of viewBox extent on a side.
    const vb = store.project.viewBox;
    const r = Math.max(vb.w, vb.h) * 0.04;
    await this.enterShapeBuilder({
      pendingLotId: lotId,
      scopeBbox: [pending.x - r, pending.y - r, r * 2, r * 2],
    });
  }

  // ──────────────────────────────────────────────────────────────────
  // Shape Builder mode
  // ──────────────────────────────────────────────────────────────────

  /**
   * Enter Shape Builder. Polygonizes the requested shapes (or all visible
   * line-like shapes if `shapeIds` is omitted) and shows the resulting
   * faces as toggleable fills. Commits as a new manual-draw lot Shape
   * keyed to `pendingLotId` if provided.
   */
  async enterShapeBuilder(opts: {
    pendingLotId?: string;
    scopeBbox?: [number, number, number, number];
    shapeIds?: string[];
    extendTolerance?: number;
    snapTolerance?: number;
  } = {}) {
    if (!store.project || !store.pid || !this.vb) return;
    if (this.drawing) this.cancelDrawing();

    const vbExtent = Math.max(this.vb.w, this.vb.h);
    const extend = opts.extendTolerance ?? vbExtent * 0.001;
    const snap = opts.snapTolerance ?? vbExtent * 0.00025;

    // Show a tentative HUD while the server works.
    this.builder = {
      faces: [],
      nodes: [],
      selectedFaceIds: new Set(),
      hoveredFaceId: null,
      pendingLotId: opts.pendingLotId,
      scopeBbox: opts.scopeBbox,
      extendTolerance: extend,
      snapTolerance: snap,
      committing: false,
    };
    this.host.classList.add("builder-mode");
    this.showHud();
    this.updateHud();

    try {
      const resp = await api.polygonize(store.pid, {
        shape_ids: opts.shapeIds,
        bbox: opts.scopeBbox,
        extend_tolerance: extend,
        snap_tolerance: snap,
      });
      if (!this.builder) return;  // user cancelled mid-fetch
      this.builder.faces = resp.faces;
      this.builder.nodes = resp.nodes;
      this.updateHud();
      this.paint();
    } catch (err: any) {
      console.error("polygonize failed", err);
      this.exitShapeBuilder();
      alert(`Shape Builder failed: ${err.message || err}`);
    }
  }

  exitShapeBuilder() {
    if (!this.builder) return;
    this.builder = null;
    this.host.classList.remove("builder-mode");
    this.hideHud();
    this.paint();
  }

  private async commitShapeBuilder() {
    const b = this.builder;
    if (!b || !store.project || !store.pid || b.committing) return;
    if (b.selectedFaceIds.size === 0) {
      alert("Select at least one face to include.");
      return;
    }
    const selectedFaces = b.faces.filter(f => b.selectedFaceIds.has(f.id));
    const rings = selectedFaces.map(f => f.polygon);

    b.committing = true;
    this.updateHud();
    try {
      const merged = await api.polygonizeUnion(store.pid, rings);
      // v1: only accept single-piece results. MultiPolygon means the user
      // picked non-adjacent faces — surface that as an error rather than
      // committing nonsense.
      if (merged.type !== "Polygon" || !merged.coordinates) {
        alert(
          "Selection forms multiple disconnected pieces. " +
          "Pick adjacent faces, or commit each piece separately."
        );
        b.committing = false;
        this.updateHud();
        return;
      }
      await this.applyBuilderResult(merged.coordinates, b.pendingLotId);
    } catch (err: any) {
      console.error("commit failed", err);
      alert(`Save failed: ${err.message || err}`);
    } finally {
      if (this.builder) {
        this.builder.committing = false;
        this.updateHud();
      }
    }
  }

  private async applyBuilderResult(
    ring: [number, number][],
    pendingLotId: string | undefined,
  ) {
    if (!store.project || !store.pid) return;
    const project = store.project;

    // No pending-lot context → assign a placeholder lot id the user can
    // rename later in the Lots panel. `unnamed-N` won't collide with real
    // numeric lot numbers and is unambiguously a placeholder.
    const lotId = pendingLotId ?? nextPlaceholderLotId(project);

    const pointsStr = ring.map(([x, y]) => `${x.toFixed(3)},${y.toFixed(3)}`).join(" ");
    const safeId = lotId.replace(/[^A-Za-z0-9._-]+/g, "_");
    const newShape: Shape = {
      id: `lot-${safeId}`,
      type: "polygon",
      geometry: { points: pointsStr },
      enabled: true,
      source_id: null,
      source_layer: "manual-draw",
      class: "lot",
      lot_id: lotId,
      label: null,
      transform: null,
      extra_attrs: {},
    };
    project.shapes = project.shapes.filter(s => s.id !== newShape.id);
    project.shapes.push(newShape);

    if (!project.lots.find(l => l.lot_id === lotId)) {
      project.lots.push({
        lot_id: lotId,
        lot_number: /^\d+$/.test(lotId) ? lotId : "",
        acres: "",
        status: "available",
        builder_ref: null,
        label_offset: { dx: 0, dy: 0 },
      });
    }
    project.pending_lots = (project.pending_lots || []).filter(p => p.lot_id !== lotId);

    this.exitShapeBuilder();
    store.markDirty();
    store.notify();
    try {
      await api.putProject(store.pid, project);
      store.markClean();
    } catch (err) {
      console.error("save failed", err);
    }
  }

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


function parseShapePoints(s: Shape): [number, number][] {
  const out: [number, number][] = [];
  const g = s.geometry || {};
  const pts = (g as any).points;
  if (typeof pts === "string") {
    for (const tok of pts.split(/\s+/)) {
      if (!tok || !tok.includes(",")) continue;
      const [xs, ys] = tok.split(",");
      const x = parseFloat(xs); const y = parseFloat(ys);
      if (Number.isFinite(x) && Number.isFinite(y)) out.push([x, y]);
    }
  }
  // Line / circle / rect endpoints are useful too for snapping near roads etc.
  if (s.type === "line") {
    const x1 = parseFloat((g as any).x1), y1 = parseFloat((g as any).y1);
    const x2 = parseFloat((g as any).x2), y2 = parseFloat((g as any).y2);
    if (Number.isFinite(x1) && Number.isFinite(y1)) out.push([x1, y1]);
    if (Number.isFinite(x2) && Number.isFinite(y2)) out.push([x2, y2]);
  }
  return out;
}


function nextPlaceholderLotId(project: { lots: { lot_id: string }[]; shapes: Shape[] }): string {
  const taken = new Set<string>();
  for (const l of project.lots) taken.add(l.lot_id);
  for (const s of project.shapes) if (s.lot_id) taken.add(s.lot_id);
  for (let n = 1; n < 10000; n++) {
    const candidate = `unnamed-${n}`;
    if (!taken.has(candidate)) return candidate;
  }
  return `unnamed-${Date.now()}`;
}


function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c] as string));
}
