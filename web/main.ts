// Bootstrap: wire tabs, mount panels, inject runtime CSS, swap right pane.

import { renderProjectPanel } from "./panels/project";
import { renderIngestPanel } from "./panels/ingest";
import { renderShapeTable } from "./panels/shape-table";
import { renderLotTable } from "./panels/lot-table";
import { renderThemePanel } from "./panels/theme";
import { renderPublishPanel } from "./panels/publish";
import { initSettings, openSettingsModal, onSettingsChange } from "./panels/settings-modal";
import { ShapeCanvas } from "./canvas";
import { store } from "./store";
import "./preview";  // self-subscribes to store + opens SSE on pid change

initSettings();

const panels: Record<string, (host: HTMLElement) => void> = {
  project: renderProjectPanel,
  ingest: renderIngestPanel,
  shapes: renderShapeTable,
  lots: renderLotTable,
  theme: renderThemePanel,
  publish: renderPublishPanel,
};

for (const [name, mount] of Object.entries(panels)) {
  const host = document.querySelector<HTMLElement>(`.panel[data-panel="${name}"]`);
  if (host) mount(host);
}

// Mount the visual canvas (it self-paints from store changes)
const canvasHost = document.getElementById("canvas-host") as HTMLDivElement;
const shapeCanvas = new ShapeCanvas(canvasHost);

// When selection style changes from the settings modal, repaint the glow filter.
onSettingsChange(() => shapeCanvas.refreshGlow());

// Panels can ask the canvas to enter Shape Builder via a DOM event so they
// don't need a direct reference. detail: { shapeIds?, scopeBbox?, ... }
document.addEventListener("mapsmith:enter-shape-builder", (e: Event) => {
  const detail = (e as CustomEvent).detail || {};
  void shapeCanvas.enterShapeBuilder(detail);
});

// Gear button → open settings modal
const settingsBtn = document.getElementById("btn-settings");
if (settingsBtn) settingsBtn.addEventListener("click", openSettingsModal);

// ── Tabs ──
const tabBtns = document.querySelectorAll<HTMLButtonElement>("nav button[data-tab]");
const panelEls = document.querySelectorAll<HTMLElement>(".panel");
const iframe = document.getElementById("preview") as HTMLIFrameElement;

function switchTab(tab: string) {
  tabBtns.forEach(b => b.classList.toggle("active", b.dataset.tab === tab));
  panelEls.forEach(p => {
    if (p.dataset.panel === tab) p.removeAttribute("hidden");
    else p.setAttribute("hidden", "");
  });
  // Right pane: canvas on Shapes tab, iframe everywhere else
  if (tab === "shapes") {
    canvasHost.removeAttribute("hidden");
    iframe.style.display = "none";
  } else {
    canvasHost.setAttribute("hidden", "");
    iframe.style.display = "";
  }
}

tabBtns.forEach(btn => btn.addEventListener("click", () => switchTab(btn.dataset.tab!)));

// ── Runtime CSS injection ──
async function syncRuntimeCss() {
  if (!store.pid) {
    document.getElementById("runtime-css")!.textContent = "";
    return;
  }
  try {
    const resp = await fetch(`/api/projects/${store.pid}/derived/css`, { cache: "no-store" });
    const text = await resp.text();
    document.getElementById("runtime-css")!.textContent = text;
  } catch (e) {
    console.warn("runtime CSS fetch failed", e);
  }
}

// ── Header status + cross-cutting concerns ──
const status = document.getElementById("status")!;
let lastPid: string | null = null;

store.subscribe(() => {
  if (!store.project) {
    status.textContent = "no project open";
    return;
  }
  status.textContent = `${store.project.display_name || store.project.name} · ${store.project.shapes.length} shapes${store.dirty ? " · unsaved" : ""}`;
  if (store.pid && store.pid !== lastPid) {
    lastPid = store.pid;
    syncRuntimeCss();
  }
});
