// Preview iframe controller. Phase 3: SSE-driven refresh.
//
// Subscribes to /api/projects/{pid}/events for the current project; debounces
// 'updated' frames into a single iframe reload. Falls back to a one-shot reload
// if the EventSource fails (e.g. server doesn't support SSE).

import { store } from "./store";

const iframe = () => document.getElementById("preview") as HTMLIFrameElement;

let currentPid: string | null = null;
let es: EventSource | null = null;
let reloadTimer: number | null = null;

export function refreshPreview() {
  if (!store.pid) {
    iframe().src = "about:blank";
    return;
  }
  iframe().src = `/api/projects/${store.pid}/preview/?v=${Date.now()}`;
}

function scheduleReload(delayMs = 80) {
  if (reloadTimer != null) return;
  reloadTimer = window.setTimeout(() => {
    reloadTimer = null;
    refreshPreview();
  }, delayMs);
}

function connect(pid: string) {
  closeStream();
  const next = new EventSource(`/api/projects/${pid}/events`);
  next.addEventListener("hello", () => {
    // Server confirms subscription. Initial load happens via main.ts → refreshPreview.
  });
  next.addEventListener("updated", () => scheduleReload());
  next.addEventListener("published", () => scheduleReload());
  next.onerror = () => {
    // EventSource auto-reconnects; we just log the first failure.
    if (next.readyState === EventSource.CLOSED) {
      console.warn(`preview SSE closed for ${pid}`);
    }
  };
  es = next;
  currentPid = pid;
}

function closeStream() {
  if (es) {
    es.close();
    es = null;
  }
  if (reloadTimer != null) {
    window.clearTimeout(reloadTimer);
    reloadTimer = null;
  }
  currentPid = null;
}

store.subscribe(() => {
  if (!store.pid) {
    closeStream();
    iframe().src = "about:blank";
    return;
  }
  if (store.pid !== currentPid) {
    connect(store.pid);
    refreshPreview();
  }
});
