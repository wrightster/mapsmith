import { api } from "../api";
import { store } from "../store";
import { refreshPreview } from "../preview";

export function renderProjectPanel(host: HTMLElement) {
  let currentPath = "";

  host.innerHTML = `
    <h2>Open or create a project</h2>

    <div class="field">
      <label>Project folder <span class="muted">(click to choose)</span></label>
      <button id="proj-path" class="path-button" type="button">
        <span class="folder-icon">📁</span>
        <span class="path-text">…</span>
      </button>
    </div>

    <div class="row">
      <button class="btn primary" id="btn-open">Open existing</button>
      <button class="btn" id="btn-create">Create new</button>
    </div>

    <div id="create-form" hidden>
      <div class="field">
        <label>Project name (slug, used in filenames)</label>
        <input id="proj-name" placeholder="riverbend" />
      </div>
      <div class="field">
        <label>Display name (used in &lt;title&gt;)</label>
        <input id="proj-display" placeholder="Riverbend — Phase One" />
      </div>
      <div class="field">
        <label>Short name (used in &lt;h1&gt;)</label>
        <input id="proj-short" placeholder="Riverbend" />
      </div>
    </div>

    <div class="divider"></div>

    <h3>Current project</h3>
    <div id="proj-info" class="muted">no project loaded</div>
  `;

  const pathBtn = host.querySelector("#proj-path") as HTMLButtonElement;
  const pathText = host.querySelector(".path-text") as HTMLSpanElement;
  const createForm = host.querySelector("#create-form") as HTMLElement;
  const info = host.querySelector("#proj-info") as HTMLElement;

  function setPath(p: string) {
    currentPath = p;
    pathText.textContent = p || "(none)";
    pathText.title = p;
  }

  // Pre-populate with the suggested default
  api.suggestPath()
    .then(r => setPath(r.path))
    .catch(() => setPath("/Users/mw/Projects/github/maps/new-project"));

  pathBtn.addEventListener("click", async () => {
    try {
      const r = await api.pickFolder(currentPath, "Choose project folder for Mapsmith");
      if (r.cancelled) return;
      if (r.path) setPath(r.path);
    } catch (e: any) {
      alert(`folder picker failed: ${e.message}`);
    }
  });

  host.querySelector("#btn-open")!.addEventListener("click", async () => {
    if (!currentPath) return alert("choose a project folder first");
    try {
      const r = await api.openProject(currentPath);
      store.setProject(r.id, r.project);
      refreshPreview();
    } catch (e: any) {
      alert(`open failed: ${e.message}`);
    }
  });

  host.querySelector("#btn-create")!.addEventListener("click", async () => {
    if (createForm.hasAttribute("hidden")) {
      createForm.removeAttribute("hidden");
      // Pre-fill name/display from the leaf folder of the chosen path
      const leaf = currentPath.split("/").filter(Boolean).pop() || "";
      const titleish = leaf.replace(/[-_]/g, " ").replace(/\b\w/g, c => c.toUpperCase());
      (host.querySelector("#proj-name") as HTMLInputElement).value = leaf;
      (host.querySelector("#proj-display") as HTMLInputElement).value = titleish;
      (host.querySelector("#proj-short") as HTMLInputElement).value = titleish;
      return;
    }
    if (!currentPath) return alert("choose a project folder first");
    const name = (host.querySelector("#proj-name") as HTMLInputElement).value.trim();
    const display = (host.querySelector("#proj-display") as HTMLInputElement).value.trim();
    const short = (host.querySelector("#proj-short") as HTMLInputElement).value.trim();
    if (!name) return alert("name required");
    try {
      const r = await api.createProject(currentPath, name, display || name, short || display || name);
      store.setProject(r.id, r.project);
      refreshPreview();
    } catch (e: any) {
      alert(`create failed: ${e.message}`);
    }
  });

  store.subscribe(() => {
    if (!store.project) {
      info.textContent = "no project loaded";
      return;
    }
    const p = store.project;
    info.innerHTML = `
      <strong>${p.display_name || p.name}</strong> (id: ${store.pid})<br/>
      <span class="muted">layout: ${p.target_layout} · shapes: ${p.shapes.length} · lots: ${p.lots.length} · builders: ${p.builders.length}${store.dirty ? " · <em>unsaved</em>" : ""}</span>
    `;
  });
}
