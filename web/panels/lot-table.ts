import { api } from "../api";
import { store } from "../store";

const STATUSES = ["available", "sold", "reserved"] as const;

export function renderLotTable(host: HTMLElement) {
  function paint() {
    if (!store.project) {
      host.innerHTML = `<div class="empty">open or create a project first</div>`;
      return;
    }
    const p = store.project;
    host.innerHTML = `
      <h2>Lots (${p.lots.length})</h2>
      <p class="muted">Edit acreage, status, and builder. Saved values flow into the published CSV.</p>

      <div class="row">
        <button class="btn" id="btn-save">Save</button>
        ${store.dirty ? '<span class="muted">unsaved</span>' : ''}
      </div>

      <table>
        <thead>
          <tr>
            <th>lot_id</th>
            <th>lot_number</th>
            <th>acres</th>
            <th>status</th>
            <th>builder</th>
          </tr>
        </thead>
        <tbody>
          ${p.lots.map((l, i) => `
            <tr data-i="${i}">
              <td>${l.lot_id}</td>
              <td><input data-field="lot_number" value="${esc(l.lot_number)}" /></td>
              <td><input data-field="acres" value="${esc(l.acres)}" /></td>
              <td>
                <select data-field="status">
                  ${STATUSES.map(s => `<option ${l.status === s ? "selected" : ""}>${s}</option>`).join("")}
                </select>
              </td>
              <td>
                <select data-field="builder_ref">
                  <option value="">—</option>
                  ${p.builders.map(b => `<option value="${b.id}" ${l.builder_ref === b.id ? "selected" : ""}>${esc(b.name)}</option>`).join("")}
                </select>
              </td>
            </tr>
          `).join("")}
        </tbody>
      </table>

      <div class="divider"></div>
      <h3>Builders (${p.builders.length})</h3>
      <p class="muted">Builder details flow into per-lot CSV columns. Click a lot's builder dropdown above to assign.</p>
      <table>
        <thead><tr><th>id</th><th>name</th><th>short</th><th>color</th><th>border</th></tr></thead>
        <tbody>
          ${p.builders.map((b, i) => `
            <tr data-bi="${i}">
              <td>${esc(b.id)}</td>
              <td><input data-bfield="name" value="${esc(b.name)}" /></td>
              <td><input data-bfield="short" value="${esc(b.short)}" /></td>
              <td><input data-bfield="color" value="${esc(b.color)}" type="color" /></td>
              <td><input data-bfield="border" value="${esc(b.border)}" type="color" /></td>
            </tr>
          `).join("")}
        </tbody>
      </table>
      <div class="row"><button class="btn" id="btn-add-builder">+ add builder</button></div>
    `;

    wire();
  }

  function wire() {
    if (!store.project) return;
    const p = store.project;

    host.querySelectorAll("tbody tr[data-i]").forEach(tr => {
      const i = parseInt((tr as HTMLElement).dataset.i || "-1", 10);
      tr.querySelectorAll<HTMLInputElement | HTMLSelectElement>("[data-field]").forEach(input => {
        input.addEventListener("change", () => {
          const lot = p.lots[i]!;
          const field = input.dataset.field!;
          if (field === "status") lot.status = input.value as any;
          else if (field === "builder_ref") lot.builder_ref = input.value || null;
          else (lot as any)[field] = input.value;
          store.markDirty();
        });
      });
    });

    host.querySelectorAll("tbody tr[data-bi]").forEach(tr => {
      const i = parseInt((tr as HTMLElement).dataset.bi || "-1", 10);
      tr.querySelectorAll<HTMLInputElement>("[data-bfield]").forEach(input => {
        input.addEventListener("change", () => {
          const b = p.builders[i]!;
          const field = input.dataset.bfield!;
          (b as any)[field] = input.value;
          store.markDirty();
        });
      });
    });

    host.querySelector("#btn-add-builder")?.addEventListener("click", () => {
      const id = `b${p.builders.length + 1}`;
      p.builders.push({ id, name: "New builder", short: "", contact: "", address: "", phone: "", email: "", color: "#888888", border: "#444444" });
      store.markDirty();
      paint();
    });

    host.querySelector("#btn-save")?.addEventListener("click", async () => {
      if (!store.pid) return;
      try {
        await api.putProject(store.pid, p);
        store.markClean();
        const iframe = document.getElementById("preview") as HTMLIFrameElement;
        if (iframe) iframe.src = `${api.previewUrl(store.pid)}?v=${Date.now()}`;
      } catch (e: any) {
        alert(`save failed: ${e.message}`);
      }
    });
  }

  paint();
  store.subscribe(paint);
}

function esc(s: string): string {
  return (s ?? "").toString().replace(/"/g, "&quot;").replace(/[<>]/g, m => ({ "<": "&lt;", ">": "&gt;" }[m]!));
}
