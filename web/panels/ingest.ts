// Plat ingest panel: pick a PDF + DXF, run the server-side pipeline, show
// the per-page result table. Auto-saves into the open project; the existing
// SSE 'updated' event triggers the canvas to refresh.

import { api, type IngestPageReport, type IngestResponse } from "../api";
import { store } from "../store";

export function renderIngestPanel(host: HTMLElement) {
  let running = false;
  let lastError = "";

  function paint() {
    if (!store.project) {
      host.innerHTML = `<div class="empty">Open a project first.</div>`;
      return;
    }
    const i = store.ingestInputs;
    const r = store.ingestResult;

    host.innerHTML = `
      <h2>Ingest plat</h2>
      <p class="muted">
        Polygonize a recorded plat PDF against the survey DXF's lot-number labels.
        Re-running replaces prior ingest output but preserves polygons you've drawn by hand.
      </p>

      <fieldset class="ingest-inputs" ${running ? "disabled" : ""}>
        <div class="ingest-row" data-drop-kind="plat-pdf">
          <label>Plat PDF</label>
          <input type="text" id="in-pdf" readonly placeholder="drop a PDF here or click Pick…" value="${escapeAttr(i.pdf_path)}"/>
          <button class="btn" id="btn-pick-pdf">Pick…</button>
        </div>
        <div class="ingest-row" data-drop-kind="survey-dxf">
          <label>Survey DXF</label>
          <input type="text" id="in-dxf" readonly placeholder="drop a DXF here or click Pick…" value="${escapeAttr(i.dxf_path)}"/>
          <button class="btn" id="btn-pick-dxf">Pick…</button>
        </div>

        <details class="ingest-advanced">
          <summary>Advanced parameters</summary>
          <div class="ingest-row">
            <label>OCR DPI</label>
            <input type="number" id="in-dpi" min="100" max="600" step="25" value="${i.ocr_dpi ?? 300}"/>
            <span class="muted">300 default; higher catches smaller labels, slower.</span>
          </div>
          <div class="ingest-row">
            <label>Min stroke width</label>
            <input type="number" id="in-stroke" min="0" max="5" step="0.05" value="${i.min_stroke ?? 0.9}"/>
            <span class="muted">PDF points; drop hatching/dimensions below this.</span>
          </div>
          <div class="ingest-row">
            <label>Snap radius</label>
            <input type="number" id="in-snap" min="0" max="5" step="0.1" value="${i.snap ?? 0.6}"/>
            <span class="muted">PDF points; merges sub-precision endpoints.</span>
          </div>
        </details>
      </fieldset>

      <div class="row" style="margin-top: 12px;">
        <button class="btn primary" id="btn-run" ${canRun() ? "" : "disabled"}>
          ${running ? "Working… (this can take 10–30 s)" : (r ? "Re-run ingest" : "Run ingest")}
        </button>
      </div>

      ${lastError ? `<div class="ingest-error">${escapeHtml(lastError)}</div>` : ""}
      ${r ? renderResult(r) : ""}
    `;

    wire();
  }

  function canRun(): boolean {
    return !running && !!store.ingestInputs.pdf_path && !!store.ingestInputs.dxf_path;
  }

  function wire() {
    host.querySelector("#btn-pick-pdf")?.addEventListener("click", async () => {
      try {
        const res = await api.pickFile(
          store.ingestInputs.pdf_path || undefined,
          "Pick the recorded plat PDF",
          ["com.adobe.pdf"],
        );
        if (res.cancelled || !res.path) return;
        store.ingestInputs.pdf_path = res.path;
        paint();
      } catch (e: any) {
        lastError = `Picker failed: ${e.message}`;
        paint();
      }
    });

    host.querySelector("#btn-pick-dxf")?.addEventListener("click", async () => {
      try {
        // DXF has no standard macOS UTI; omit the type filter and let the
        // user navigate freely. (Restricting to "public.data" excludes DXF
        // on some setups.)
        const res = await api.pickFile(
          store.ingestInputs.dxf_path || undefined,
          "Pick the survey DXF",
        );
        if (res.cancelled || !res.path) return;
        store.ingestInputs.dxf_path = res.path;
        paint();
      } catch (e: any) {
        lastError = `Picker failed: ${e.message}`;
        paint();
      }
    });

    // Advanced parameter fields update store on change
    host.querySelector<HTMLInputElement>("#in-dpi")?.addEventListener("change", e => {
      const v = parseInt((e.target as HTMLInputElement).value, 10);
      if (Number.isFinite(v)) store.ingestInputs.ocr_dpi = v;
    });
    host.querySelector<HTMLInputElement>("#in-stroke")?.addEventListener("change", e => {
      const v = parseFloat((e.target as HTMLInputElement).value);
      if (Number.isFinite(v)) store.ingestInputs.min_stroke = v;
    });
    host.querySelector<HTMLInputElement>("#in-snap")?.addEventListener("change", e => {
      const v = parseFloat((e.target as HTMLInputElement).value);
      if (Number.isFinite(v)) store.ingestInputs.snap = v;
    });

    host.querySelector("#btn-run")?.addEventListener("click", async () => {
      if (!canRun() || !store.pid) return;
      running = true;
      lastError = "";
      paint();
      try {
        const result = await api.ingestPlat(store.pid, { ...store.ingestInputs });
        store.ingestResult = result;
        // SSE 'updated' will trigger the canvas refresh via preview.ts;
        // re-fetch the project here so the local store is current immediately.
        const fresh = await api.getProject(store.pid);
        store.setProject(store.pid, fresh);
        // setProject cleared ingestInputs since pid is unchanged — re-paint
        // restores them from what we stashed.
        store.ingestResult = result;
      } catch (e: any) {
        lastError = friendlyError(e?.message || "ingest failed");
      } finally {
        running = false;
        paint();
      }
    });

    host.querySelector("#btn-open-canvas")?.addEventListener("click", () => {
      // Programmatically click the Shapes tab so the canvas comes into view.
      document.querySelector<HTMLButtonElement>(`nav button[data-tab="shapes"]`)?.click();
    });

    // ── Drag-and-drop targets ──
    // Each ingest-row is a drop zone; dropping a PDF/DXF uploads it via
    // the upload-source endpoint and stashes the saved path in the store.
    host.querySelectorAll<HTMLElement>(".ingest-row[data-drop-kind]").forEach(row => {
      const kind = row.dataset.dropKind as "plat-pdf" | "survey-dxf";

      row.addEventListener("dragenter", e => {
        if (!hasFileDrag(e)) return;
        e.preventDefault();
        row.classList.add("drop-active");
      });
      row.addEventListener("dragover", e => {
        if (!hasFileDrag(e)) return;
        e.preventDefault();
        e.dataTransfer!.dropEffect = running ? "none" : "copy";
        row.classList.add("drop-active");
      });
      row.addEventListener("dragleave", e => {
        // Only un-highlight when leaving the row, not bubbling between children
        if (row.contains(e.relatedTarget as Node)) return;
        row.classList.remove("drop-active");
      });
      row.addEventListener("drop", async e => {
        e.preventDefault();
        row.classList.remove("drop-active");
        if (running || !store.pid) return;
        const file = e.dataTransfer?.files?.[0];
        if (!file) return;

        const ext = file.name.toLowerCase().split(".").pop() || "";
        const okExt = kind === "plat-pdf"
          ? ext === "pdf"
          : (ext === "dxf" || ext === "dwg");
        if (!okExt) {
          lastError = `Expected ${kind === "plat-pdf" ? "a .pdf" : "a .dxf or .dwg"} file; got “${file.name}”.`;
          paint();
          return;
        }
        try {
          const { path } = await api.uploadSource(store.pid, kind, file);
          if (kind === "plat-pdf") store.ingestInputs.pdf_path = path;
          else store.ingestInputs.dxf_path = path;
          lastError = "";
          paint();
        } catch (err: any) {
          lastError = `Upload failed: ${err.message}`;
          paint();
        }
      });
    });
  }

  function renderResult(r: IngestResponse): string {
    const matched = r.summary.matched_lots;
    const pending = r.summary.pending_lots;
    const total = r.dxf_label_total;
    const noLabels = total === 0;
    return `
      <div class="ingest-result">
        ${noLabels ? `
          <div class="ingest-warning">
            <b>No lot-number labels found in the DXF.</b>
            The lot-number layer probably uses a different name than the defaults
            (<code>C-PROP-LOTNUM</code> / <code>C-PROP-LOTNUM-PHASE&nbsp;1</code>).
            Edit <code>server/ingest/match.py:31</code> (<code>DXF_LOT_LABEL_LAYERS</code>)
            and re-run.
          </div>
        ` : `
          <h3>Result</h3>
          <p>
            Matched <b>${matched}</b> of <b>${total}</b> lot labels.
            <b>${pending}</b> still need polygons — they're shown as red dots on the canvas.
          </p>
          <div class="row" style="margin-bottom: 8px;">
            <button class="btn" id="btn-open-canvas">Open in canvas →</button>
          </div>
          <table class="ingest-table">
            <thead>
              <tr><th>page</th><th>segs</th><th>polys</th><th>lot polys</th><th>OCR</th><th>corr</th><th>inliers</th><th>resid ft</th><th>matched</th></tr>
            </thead>
            <tbody>
              ${r.per_page.map(renderPageRow).join("")}
            </tbody>
          </table>
          <p class="muted" style="margin-top: 8px;">
            A page with 0 inliers or a residual much above 30 ft means RANSAC didn't find consensus —
            that sheet's matches are unreliable.
          </p>
        `}
      </div>
    `;
  }

  function renderPageRow(p: IngestPageReport): string {
    const resid = p.residual_ft === null ? "—" : p.residual_ft.toFixed(1);
    const lowInliers = p.inliers < 3;
    return `
      <tr class="${lowInliers ? "warning" : ""}">
        <td>${p.page}</td>
        <td>${p.segments}</td>
        <td>${p.polygons}</td>
        <td>${p.lot_polygons}</td>
        <td>${p.ocr_labels}</td>
        <td>${p.correspondences}</td>
        <td>${p.inliers}</td>
        <td>${resid}</td>
        <td><b>${p.matched}</b></td>
      </tr>
    `;
  }

  paint();
  store.subscribe(paint);
}


// `dataTransfer.items` carries the kind=file payload we care about.
// Other drag sources (text selections, in-page DOM nodes) don't, and we
// must not preventDefault on those, or the browser eats them silently.
function hasFileDrag(e: DragEvent): boolean {
  const dt = e.dataTransfer;
  if (!dt) return false;
  if (dt.types && Array.from(dt.types).includes("Files")) return true;
  return false;
}


// Translate the most common server-error messages into friendlier hints.
function friendlyError(raw: string): string {
  if (/tesseract/i.test(raw) && /install/i.test(raw)) {
    return `${raw}\n\nOn macOS: brew install tesseract`;
  }
  if (/pdf not found/i.test(raw) || /dxf not found/i.test(raw)) {
    return `${raw} — re-pick the file, the path may have moved.`;
  }
  return raw;
}


function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, c => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c] as string
  ));
}

function escapeAttr(s: string): string {
  return escapeHtml(s);
}
