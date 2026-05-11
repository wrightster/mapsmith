// In-memory project state + selection + tiny pub/sub.

import type { IngestRequest, IngestResponse, Project } from "./api";

type Listener = () => void;

export class Store {
  pid: string | null = null;
  project: Project | null = null;
  candidates: any[] = [];        // last upload's candidates, awaiting merge
  selection: Set<string> = new Set();   // currently selected shape ids
  dirty = false;
  // Plat-ingest panel state — survives tab switches, cleared when project changes.
  ingestInputs: IngestRequest = { pdf_path: "", dxf_path: "" };
  ingestResult: IngestResponse | null = null;
  private listeners: Set<Listener> = new Set();

  subscribe(fn: Listener): () => void {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  notify() {
    for (const fn of this.listeners) fn();
  }

  setProject(pid: string, project: Project) {
    const sameProject = this.pid === pid;
    this.pid = pid;
    this.project = project;
    this.candidates = [];
    this.selection = new Set();
    this.dirty = false;
    if (!sameProject) {
      this.ingestInputs = { pdf_path: "", dxf_path: "" };
      this.ingestResult = null;
    }
    this.notify();
  }

  setCandidates(c: any[]) {
    this.candidates = c;
    this.notify();
  }

  // ── selection ──
  replaceSelection(ids: string[]) {
    this.selection = new Set(ids);
    this.notify();
  }
  addToSelection(id: string) {
    this.selection.add(id);
    this.notify();
  }
  toggleSelection(id: string) {
    if (this.selection.has(id)) this.selection.delete(id);
    else this.selection.add(id);
    this.notify();
  }
  clearSelection() {
    if (this.selection.size === 0) return;
    this.selection.clear();
    this.notify();
  }
  selectedShapes() {
    if (!this.project) return [];
    return this.project.shapes.filter(s => this.selection.has(s.id));
  }

  markDirty() {
    this.dirty = true;
    this.notify();
  }

  markClean() {
    this.dirty = false;
    this.notify();
  }
}

export const store = new Store();
