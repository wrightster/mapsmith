// Settings modal: theme, nav color, selection style, process controls.
// Persists user prefs in localStorage; CSS variables drive the visual side.

import { api } from "../api";

const LS_KEY = "mapsmith.settings.v1";

interface Settings {
  theme: "light" | "dark";
  navColor: string;
  selectColor: string;
  selectWidth: number;   // stroke-width
  selectGlow: number;    // glow blur radius (px)
}

const DEFAULTS: Settings = {
  theme: "light",
  navColor: "#3a4a2e",
  selectColor: "#ff6a00",
  selectWidth: 2,
  selectGlow: 10,
};

function load(): Settings {
  try {
    const raw = localStorage.getItem(LS_KEY);
    if (!raw) return { ...DEFAULTS };
    const parsed = JSON.parse(raw);
    return { ...DEFAULTS, ...parsed };
  } catch {
    return { ...DEFAULTS };
  }
}

function save(s: Settings) {
  localStorage.setItem(LS_KEY, JSON.stringify(s));
}

let current: Settings = load();
const listeners = new Set<() => void>();

function apply(s: Settings) {
  document.body.setAttribute("data-theme", s.theme);
  const root = document.documentElement;
  root.style.setProperty("--nav-bg", s.navColor);
  root.style.setProperty("--select-color", s.selectColor);
  root.style.setProperty("--select-width", String(s.selectWidth));
  root.style.setProperty("--select-glow", String(s.selectGlow));
  listeners.forEach(fn => fn());
}

export function onSettingsChange(fn: () => void) { listeners.add(fn); }

export function initSettings() {
  apply(current);
}

interface ProcRow {
  name: string;
  running: boolean;
  pid: number | null;
}

export function openSettingsModal() {
  const dlg = document.getElementById("settings-modal") as HTMLDialogElement;
  if (!dlg) return;

  dlg.innerHTML = `
    <form method="dialog" class="modal-header">
      <h2>Settings</h2>
      <button class="modal-close" type="submit" value="cancel" aria-label="Close">×</button>
    </form>
    <div class="modal-body">

      <div class="settings-section">
        <h3>Appearance</h3>
        <div class="settings-row">
          <label>Theme</label>
          <div class="theme-toggle" id="theme-toggle">
            <button type="button" data-theme="light">Light</button>
            <button type="button" data-theme="dark">Dark</button>
          </div>
          <span></span>
        </div>
        <div class="settings-row">
          <label>Nav bar color</label>
          <input type="color" id="set-nav-color" />
          <button type="button" class="reset-btn" data-reset="navColor">reset</button>
        </div>
      </div>

      <div class="settings-section">
        <h3>Shape selection</h3>
        <div class="settings-row">
          <label>Color</label>
          <input type="color" id="set-sel-color" />
          <button type="button" class="reset-btn" data-reset="selectColor">reset</button>
        </div>
        <div class="settings-row">
          <label>Stroke width</label>
          <input type="range" id="set-sel-width" min="1" max="8" step="0.5" />
          <span class="val" id="val-sel-width"></span>
        </div>
        <div class="settings-row">
          <label>Glow strength</label>
          <input type="range" id="set-sel-glow" min="0" max="30" step="1" />
          <span class="val" id="val-sel-glow"></span>
        </div>
      </div>

      <div class="settings-section">
        <h3>Processes</h3>
        <div id="proc-list">
          <div class="muted" style="padding: 8px 0;">loading…</div>
        </div>
      </div>

    </div>
  `;

  // ── Appearance bindings ──
  const themeBtns = dlg.querySelectorAll<HTMLButtonElement>("#theme-toggle button");
  const paintTheme = () => themeBtns.forEach(b => b.classList.toggle("active", b.dataset.theme === current.theme));
  paintTheme();
  themeBtns.forEach(b => b.addEventListener("click", () => {
    current.theme = b.dataset.theme as "light" | "dark";
    save(current); apply(current); paintTheme();
  }));

  const navColor = dlg.querySelector<HTMLInputElement>("#set-nav-color")!;
  navColor.value = current.navColor;
  navColor.addEventListener("input", () => {
    current.navColor = navColor.value;
    save(current); apply(current);
  });

  // ── Selection bindings ──
  const selColor = dlg.querySelector<HTMLInputElement>("#set-sel-color")!;
  const selWidth = dlg.querySelector<HTMLInputElement>("#set-sel-width")!;
  const selGlow = dlg.querySelector<HTMLInputElement>("#set-sel-glow")!;
  const valWidth = dlg.querySelector<HTMLSpanElement>("#val-sel-width")!;
  const valGlow = dlg.querySelector<HTMLSpanElement>("#val-sel-glow")!;

  selColor.value = current.selectColor;
  selWidth.value = String(current.selectWidth);
  selGlow.value = String(current.selectGlow);
  valWidth.textContent = String(current.selectWidth);
  valGlow.textContent = String(current.selectGlow);

  selColor.addEventListener("input", () => {
    current.selectColor = selColor.value;
    save(current); apply(current);
  });
  selWidth.addEventListener("input", () => {
    current.selectWidth = Number(selWidth.value);
    valWidth.textContent = selWidth.value;
    save(current); apply(current);
  });
  selGlow.addEventListener("input", () => {
    current.selectGlow = Number(selGlow.value);
    valGlow.textContent = selGlow.value;
    save(current); apply(current);
  });

  dlg.querySelectorAll<HTMLButtonElement>(".reset-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.reset as keyof Settings;
      (current as any)[key] = (DEFAULTS as any)[key];
      save(current); apply(current);
      // Refresh inputs to match
      navColor.value = current.navColor;
      selColor.value = current.selectColor;
    });
  });

  // ── Process controls ──
  const procList = dlg.querySelector<HTMLDivElement>("#proc-list")!;
  const refreshProcs = async () => {
    try {
      const r = await api.listProcesses();
      paintProcs(procList, r.processes);
    } catch (e: any) {
      procList.innerHTML = `<div class="muted">failed to load: ${e.message}</div>`;
    }
  };
  refreshProcs();

  dlg.addEventListener("close", () => {
    // nothing to clean up; dialog content rebuilt on next open
  }, { once: true });

  if (!dlg.open) dlg.showModal();
}

function paintProcs(host: HTMLDivElement, procs: ProcRow[]) {
  host.innerHTML = "";
  for (const p of procs) {
    const isPython = p.name === "python";
    const row = document.createElement("div");
    row.className = "proc-row";
    row.innerHTML = `
      <div>
        <span class="proc-name"></span>
        <div class="proc-status ${p.running ? "running" : ""}"></div>
      </div>
      <button type="button" class="btn" data-act="start">Run</button>
      <button type="button" class="btn" data-act="stop">${isPython ? "Quit" : "Kill"}</button>
      <button type="button" class="btn" data-act="restart">Restart</button>
      <span></span>
    `;
    (row.querySelector(".proc-name") as HTMLElement).textContent = labelFor(p.name);
    (row.querySelector(".proc-status") as HTMLElement).textContent =
      p.running ? `running · pid ${p.pid}` : "stopped";

    const startBtn = row.querySelector<HTMLButtonElement>('[data-act="start"]')!;
    const stopBtn = row.querySelector<HTMLButtonElement>('[data-act="stop"]')!;
    const restartBtn = row.querySelector<HTMLButtonElement>('[data-act="restart"]')!;

    startBtn.disabled = p.running;
    stopBtn.disabled = !p.running;

    const act = async (a: "start" | "stop" | "restart") => {
      [startBtn, stopBtn, restartBtn].forEach(b => b.disabled = true);
      try {
        await api.actProcess(p.name, a);
        if (p.name === "python" && (a === "stop" || a === "restart")) {
          // Server is going away — reflect that and bail without re-fetching.
          host.innerHTML = `<div class="muted">python server is ${a === "stop" ? "shutting down" : "restarting"}…</div>`;
          return;
        }
      } catch (e: any) {
        alert(`${a} ${p.name} failed: ${e.message}`);
      }
      // Re-poll to repaint statuses
      try {
        const r = await api.listProcesses();
        paintProcs(host, r.processes);
      } catch { /* ignore */ }
    };

    startBtn.addEventListener("click", () => act("start"));
    stopBtn.addEventListener("click", () => act("stop"));
    restartBtn.addEventListener("click", () => act("restart"));

    host.appendChild(row);
  }
}

function labelFor(name: string): string {
  switch (name) {
    case "build": return "npm run build";
    case "dev": return "npm run dev";
    case "python": return "python server (mapsmith)";
    default: return name;
  }
}
