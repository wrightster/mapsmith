import { api, type FileChange } from "../api";
import { store } from "../store";

export function renderPublishPanel(host: HTMLElement) {
  function paint(diff: FileChange[] | null = null, msg = "") {
    if (!store.project) {
      host.innerHTML = `<div class="empty">open a project first</div>`;
      return;
    }
    host.innerHTML = `
      <h2>Publish</h2>
      <p class="muted">Stages files into <code>${store.project.target_layout === "flat" ? "the project root" : "<code>public.next/</code>"}</code>, shows the diff, then atomic-renames into place on commit. The previous <code>public/</code> is backed up to <code>.mapsmith/backups/{ts}/</code>.</p>

      <div class="row">
        <button class="btn primary" id="btn-stage">Stage publish</button>
        ${diff && diff.some(f => f.status !== "unchanged") ? '<button class="btn primary" id="btn-commit">Commit</button>' : ''}
      </div>

      ${msg ? `<p>${msg}</p>` : ""}

      ${diff ? renderDiff(diff) : ""}
    `;

    host.querySelector("#btn-stage")?.addEventListener("click", async () => {
      if (!store.pid) return;
      try {
        const r = await api.publishStage(store.pid);
        paint(r.files);
      } catch (e: any) {
        alert(`stage failed: ${e.message}`);
      }
    });

    host.querySelector("#btn-commit")?.addEventListener("click", async () => {
      if (!store.pid) return;
      if (!confirm("Commit will overwrite public/ (after backup). Proceed?")) return;
      try {
        const r = await api.publishCommit(store.pid);
        paint(null, `Committed at ${r.at}. Backup snapshot saved.`);
      } catch (e: any) {
        alert(`commit failed: ${e.message}`);
      }
    });
  }

  function renderDiff(files: FileChange[]): string {
    return `
      <h3>Diff</h3>
      <table class="diff-table">
        <thead>
          <tr><th>file</th><th>status</th><th>before</th><th>after</th></tr>
        </thead>
        <tbody>
          ${files.map(f => `
            <tr class="${f.status}">
              <td>${f.path}</td>
              <td>${f.status}</td>
              <td>${f.size_before ?? "—"}</td>
              <td>${f.size_after ?? "—"}</td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    `;
  }

  paint();
  store.subscribe(() => paint());
}
