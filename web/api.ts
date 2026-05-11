// Thin fetch wrappers around the Mapsmith API.

export interface Project {
  schema_version: number;
  name: string;
  display_name: string;
  short_name: string;
  target_layout: "public" | "flat";
  viewBox: { x: number; y: number; w: number; h: number; padding: number };
  shapes: Shape[];
  lots: Lot[];
  builders: Builder[];
  pending_lots?: PendingLot[];
  theme: any;
  assets: any;
  overlays: any;
  import_rules: any[];
  last_publish: any;
  [key: string]: any;
}

export interface PendingLot {
  lot_id: string;
  x: number;
  y: number;
  source: string;
  note: string;
}

export interface Shape {
  id: string;
  type: string;
  geometry: any;
  enabled: boolean;
  source_id: string | null;
  source_layer: string | null;
  class: string | null;
  lot_id: string | null;
  label: string | null;
  transform: string | null;
  extra_attrs: Record<string, string>;
}

export interface Lot {
  lot_id: string;
  lot_number: string;
  acres: string;
  status: "available" | "sold" | "reserved";
  builder_ref: string | null;
  label_offset: { dx: number; dy: number };
}

export interface Builder {
  id: string;
  name: string;
  short: string;
  contact: string;
  address: string;
  phone: string;
  email: string;
  color: string;
  border: string;
}

export interface Candidate {
  id: string;
  source_id: string | null;
  source_class: string | null;
  source_layer: string | null;
  type: string;
  geometry: any;
  bbox: number[] | null;
  centroid: number[] | null;
  inferred_class: string | null;
  inferred_lot_id: string | null;
  text: string | null;
}

export interface IngestPageReport {
  page: number;
  segments: number;
  polygons: number;
  lot_polygons: number;
  ocr_labels: number;
  correspondences: number;
  inliers: number;
  residual_ft: number | null;
  matched: number;
}

export interface IngestResponse {
  ok: true;
  summary: {
    matched_lots: number;
    pending_lots: number;
    shapes_added: number;
    lots_added: number;
  };
  per_page: IngestPageReport[];
  dxf_label_total: number;
}

export interface IngestRequest {
  pdf_path: string;
  dxf_path: string;
  ocr_dpi?: number;
  min_stroke?: number;
  snap?: number;
}

export interface PolygonizeRequest {
  shape_ids?: string[];
  bbox?: [number, number, number, number];
  extend_tolerance?: number;
  snap_tolerance?: number;
}

export interface PolygonizeFace {
  id: string;
  polygon: [number, number][];      // outer ring, closed
  centroid: [number, number];
  area: number;
}

export interface PolygonizeStats {
  input_segments: number;
  extended_segments: number;
  noded_segments: number;
  faces: number;
  nodes: number;
}

export interface PolygonizeResponse {
  faces: PolygonizeFace[];
  nodes: [number, number][];
  stats: PolygonizeStats;
}

export interface UnionResponse {
  type: "Polygon" | "MultiPolygon";
  coordinates?: [number, number][];                       // Polygon
  holes?: [number, number][][];                            // Polygon
  pieces?: { coordinates: [number, number][]; holes: [number, number][][] }[];  // MultiPolygon
}

export interface FileChange {
  path: string;
  status: "added" | "modified" | "removed" | "unchanged";
  size_before: number | null;
  size_after: number | null;
  sha_before: string | null;
  sha_after: string | null;
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      // result is "data:<mime>;base64,<payload>" — strip the prefix.
      const s = reader.result as string;
      const i = s.indexOf(",");
      resolve(i >= 0 ? s.slice(i + 1) : s);
    };
    reader.onerror = () => reject(reader.error || new Error("FileReader failed"));
    reader.readAsDataURL(file);
  });
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method, headers: {} };
  if (body !== undefined) {
    (init.headers as Record<string, string>)["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const resp = await fetch(url, init);
  if (!resp.ok) {
    let detail = "";
    try { detail = (await resp.json()).error ?? ""; } catch {}
    throw new Error(`${method} ${url} → ${resp.status} ${detail}`);
  }
  return resp.json() as Promise<T>;
}

export const api = {
  listProjects: () =>
    request<{ projects: { id: string; root: string; name: string }[] }>("GET", "/api/projects"),

  openProject: (path: string) =>
    request<{ id: string; root: string; project: Project }>(
      "POST", "/api/projects", { path, mode: "open" }
    ),

  createProject: (path: string, name: string, display_name: string, short_name: string) =>
    request<{ id: string; root: string; project: Project }>(
      "POST", "/api/projects", { path, mode: "create", name, display_name, short_name }
    ),

  getProject: (pid: string) =>
    request<Project>("GET", `/api/projects/${pid}`),

  putProject: (pid: string, project: Project) =>
    request<{ ok: boolean }>("PUT", `/api/projects/${pid}`, project),

  importFile: async (pid: string, file: File) => {
    const ext = file.name.toLowerCase().split(".").pop() || "";
    if (ext === "svg") {
      const text = await file.text();
      return request<{ viewBox: any; candidates: Candidate[]; layers: string[] }>(
        "POST", `/api/projects/${pid}/import`,
        { kind: "svg", filename: file.name, content: text }
      );
    }
    if (ext === "dxf" || ext === "dwg") {
      const content_b64 = await fileToBase64(file);
      return request<{ viewBox: any; candidates: Candidate[]; layers: string[] }>(
        "POST", `/api/projects/${pid}/import`,
        { kind: ext, filename: file.name, content_b64 }
      );
    }
    throw new Error(`unsupported file type: .${ext}`);
  },

  updateImportRules: (pid: string, rules: { match: any; assign: any }[]) =>
    request<{ ok: boolean; rules: any[] }>(
      "POST", `/api/projects/${pid}/import-rules`, { rules }
    ),

  uploadSource: async (
    pid: string,
    kind: "plat-pdf" | "survey-dxf",
    file: File,
  ): Promise<{ path: string; filename: string }> => {
    const content_b64 = await fileToBase64(file);
    return request<{ path: string; filename: string }>(
      "POST", `/api/projects/${pid}/upload-source`,
      { kind, filename: file.name, content_b64 },
    );
  },

  ingestPlat: async (pid: string, body: IngestRequest): Promise<IngestResponse> => {
    // The ingest runs OCR + polygonize across every PDF page; can take 30+ s
    // on large plats. We don't set a client timeout — let it block until done.
    const resp = await fetch(`/api/projects/${pid}/ingest-plat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!resp.ok) {
      let detail = "";
      try { detail = (await resp.json()).error ?? ""; } catch {}
      throw new Error(detail || `ingest failed (${resp.status})`);
    }
    return resp.json() as Promise<IngestResponse>;
  },

  polygonize: (pid: string, body: PolygonizeRequest) =>
    request<PolygonizeResponse>("POST", `/api/projects/${pid}/polygonize`, body),

  polygonizeUnion: (pid: string, polygons: [number, number][][]) =>
    request<UnionResponse>("POST", `/api/projects/${pid}/polygonize/union`, { polygons }),

  publishStage: (pid: string) =>
    request<{ project_root: string; staging_dir: string; target_dir: string; files: FileChange[] }>(
      "POST", `/api/projects/${pid}/publish`
    ),

  publishCommit: (pid: string) =>
    request<{ at: string; target_dir: string; files: any; runtime_version: string }>(
      "POST", `/api/projects/${pid}/publish/commit`
    ),

  previewUrl: (pid: string) => `/api/projects/${pid}/preview/`,

  suggestPath: () => request<{ path: string }>("GET", "/api/suggest-path"),

  getSettings: () =>
    request<{ projects_dir: string }>("GET", "/api/settings"),

  putSettings: (settings: { projects_dir?: string }) =>
    request<{ projects_dir: string }>("PUT", "/api/settings", settings),

  listRecentProjects: () =>
    request<{
      projects_dir: string;
      projects: { path: string; name: string; display_name: string; mtime: number }[];
    }>("GET", "/api/recent-projects"),

  slugify: (name: string) =>
    request<{ slug: string }>("POST", "/api/slugify", { name }),

  pickFolder: (default_path?: string, prompt?: string) =>
    request<{ path?: string; cancelled?: boolean }>(
      "POST", "/api/pick-folder", { default_path, prompt }
    ),

  pickFile: (default_path?: string, prompt?: string, of_type?: string[]) =>
    request<{ path?: string; cancelled?: boolean }>(
      "POST", "/api/pick-file", { default_path, prompt, of_type }
    ),

  revealInFinder: (path: string) =>
    request<{ opened: string }>("POST", "/api/reveal-in-finder", { path }),

  listProcesses: () =>
    request<{ processes: { name: string; running: boolean; pid: number | null; exit_code: number | null }[] }>(
      "GET", "/api/processes"
    ),

  actProcess: (name: string, action: "start" | "stop" | "restart") =>
    request<Record<string, any>>("POST", `/api/processes/${name}`, { action }),
};
