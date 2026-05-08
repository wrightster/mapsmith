import { api } from "../api";
import { store } from "../store";
import { refreshPreview } from "../preview";

interface RecentProject {
  path: string;
  name: string;
  display_name: string;
  mtime: number;
}

export function renderProjectPanel(host: HTMLElement) {
  let projectsDir = "";
  let recents: RecentProject[] = [];
  let selectedPath: string | null = null;
  let createName = "";

  host.innerHTML = `
    <h2>Open or create a project</h2>

    <div class="field">
      <label>Projects directory <span class="muted">(click to choose)</span></label>
      <button id="proj-dir" class="path-button" type="button">
        <span class="folder-icon">📁</span>
        <span class="path-text">…</span>
      </button>
    </div>

    <h3>Recent projects</h3>
    <ul id="recent-list" class="recent-list"></ul>

    <div class="row">
      <button class="btn primary" id="btn-open" disabled>Open existing</button>
      <button class="btn" id="btn-browse">Browse for project…</button>
    </div>

    <div class="divider"></div>

    <h3>Create new</h3>
    <div class="field">
      <label>Name <span class="muted">(used as the H1 is set on the Theme panel)</span></label>
      <input id="proj-name" placeholder="Riverbend" autocomplete="off" />
      <div class="muted slug-preview" id="slug-preview"></div>
    </div>

    <div class="divider"></div>

    <h3>Current project</h3>
    <div id="proj-info" class="muted">no project loaded</div>

    <div class="panel-footer">
      <button class="btn primary" id="btn-build" disabled>Build</button>
    </div>
  `;

  const dirBtn = host.querySelector("#proj-dir") as HTMLButtonElement;
  const dirText = dirBtn.querySelector(".path-text") as HTMLSpanElement;
  const recentList = host.querySelector("#recent-list") as HTMLUListElement;
  const openBtn = host.querySelector("#btn-open") as HTMLButtonElement;
  const browseBtn = host.querySelector("#btn-browse") as HTMLButtonElement;
  const buildBtn = host.querySelector("#btn-build") as HTMLButtonElement;
  const nameInput = host.querySelector("#proj-name") as HTMLInputElement;
  const slugPreview = host.querySelector("#slug-preview") as HTMLDivElement;
  const info = host.querySelector("#proj-info") as HTMLElement;

  function setProjectsDir(p: string) {
    projectsDir = p;
    dirText.textContent = p || "(none)";
    dirText.title = p;
  }

  function paintRecents() {
    recentList.innerHTML = "";
    if (recents.length === 0) {
      const li = document.createElement("li");
      li.className = "recent-empty muted";
      li.textContent = "no projects in this folder yet";
      recentList.appendChild(li);
      return;
    }
    for (const r of recents) {
      const li = document.createElement("li");
      li.className = "recent-item";
      li.dataset.path = r.path;
      if (r.path === selectedPath) li.classList.add("selected");
      const when = new Date(r.mtime * 1000).toLocaleString();
      li.innerHTML = `
        <div class="recent-name"></div>
        <div class="recent-meta muted"></div>
      `;
      (li.querySelector(".recent-name") as HTMLDivElement).textContent = r.display_name;
      (li.querySelector(".recent-meta") as HTMLDivElement).textContent = `${r.path} · ${when}`;
      li.addEventListener("click", () => {
        selectedPath = r.path;
        paintRecents();
        updateOpenState();
      });
      li.addEventListener("dblclick", () => {
        selectedPath = r.path;
        openSelected();
      });
      recentList.appendChild(li);
    }
  }

  function updateOpenState() {
    openBtn.disabled = !selectedPath;
  }

  function updateBuildState() {
    buildBtn.disabled = createName.trim().length === 0 || !projectsDir;
  }

  async function refreshRecents() {
    try {
      const r = await api.listRecentProjects();
      setProjectsDir(r.projects_dir);
      recents = r.projects;
      // Keep selection if still present, otherwise drop it.
      if (selectedPath && !recents.some(p => p.path === selectedPath)) {
        selectedPath = null;
      }
      paintRecents();
      updateOpenState();
      updateBuildState();
    } catch (e: any) {
      console.warn("listRecentProjects failed", e);
    }
  }

  async function openSelected() {
    if (!selectedPath) return;
    try {
      const r = await api.openProject(selectedPath);
      store.setProject(r.id, r.project);
      refreshPreview();
    } catch (e: any) {
      alert(`open failed: ${e.message}`);
    }
  }

  // ── wire events ──
  dirBtn.addEventListener("click", async () => {
    try {
      const r = await api.pickFolder(projectsDir, "Choose your projects directory");
      if (r.cancelled || !r.path) return;
      const updated = await api.putSettings({ projects_dir: r.path });
      setProjectsDir(updated.projects_dir);
      selectedPath = null;
      await refreshRecents();
    } catch (e: any) {
      alert(`could not set projects directory: ${e.message}`);
    }
  });

  openBtn.addEventListener("click", openSelected);

  browseBtn.addEventListener("click", async () => {
    try {
      const r = await api.pickFolder(projectsDir, "Pick a project folder to open");
      if (r.cancelled || !r.path) return;
      const open = await api.openProject(r.path);
      store.setProject(open.id, open.project);
      refreshPreview();
      // Bring it back into the recents list next refresh.
      refreshRecents();
    } catch (e: any) {
      alert(`open failed: ${e.message}`);
    }
  });

  let slugTimer: number | null = null;
  nameInput.addEventListener("input", () => {
    createName = nameInput.value;
    updateBuildState();
    if (slugTimer != null) window.clearTimeout(slugTimer);
    slugTimer = window.setTimeout(async () => {
      slugTimer = null;
      const trimmed = createName.trim();
      if (!trimmed) {
        slugPreview.textContent = "";
        return;
      }
      try {
        const r = await api.slugify(trimmed);
        slugPreview.textContent = r.slug
          ? `slug: ${r.slug} → ${projectsDir}/${r.slug}/`
          : "(name produces an empty slug)";
      } catch {
        slugPreview.textContent = "";
      }
    }, 120);
  });

  buildBtn.addEventListener("click", async () => {
    const name = createName.trim();
    if (!name) return;
    if (!projectsDir) return alert("choose a projects directory first");
    let slug = "";
    try {
      slug = (await api.slugify(name)).slug;
    } catch (e: any) {
      return alert(`slugify failed: ${e.message}`);
    }
    if (!slug) return alert("name produces an empty slug — try different characters");
    const path = `${projectsDir.replace(/\/$/, "")}/${slug}`;
    try {
      const r = await api.createProject(path, slug, name, name);
      store.setProject(r.id, r.project);
      refreshPreview();
      nameInput.value = "";
      createName = "";
      slugPreview.textContent = "";
      updateBuildState();
      refreshRecents();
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

  // Initial load.
  refreshRecents();
}
