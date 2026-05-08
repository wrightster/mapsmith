"""
Publish orchestration.

Builds derived files into <project>/public.next/, computes a file-level diff
against <project>/public/, returns a structured result for the SPA to render.
A second `commit` step renames public.next/ → public/ atomically after backing
the previous public/ up to .mapsmith/backups/{ts}/.
"""
from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from server.pipeline.render import DerivedFiles, render
from server.schema.mapsmith_schema import LastPublish, Project


@dataclass
class FileChange:
    path: str
    status: str  # "added" | "modified" | "removed" | "unchanged"
    size_before: int | None = None
    size_after: int | None = None
    sha_before: str | None = None
    sha_after: str | None = None


@dataclass
class PublishStaged:
    project_root: str
    staging_dir: str
    target_dir: str
    files: list[FileChange] = field(default_factory=list)


def stage(project: Project, project_root: Path, runtime_dir: Path) -> PublishStaged:
    """Build derived files into <project_root>/public.next/, compute diff vs public/."""
    target = project_root / project.target_layout  # "public" or "flat"
    if project.target_layout == "flat":
        # Flat layout has no separate output dir; publish into project_root.
        target = project_root

    staging = project_root / "public.next"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)

    # Read runtime templates
    runtime_html = (runtime_dir / "index.html").read_text(encoding="utf-8")
    runtime_css = (runtime_dir / "map-styles.css").read_text(encoding="utf-8")

    derived = render(project, runtime_html, runtime_css)

    # Map derived files to their destination filenames
    name = project.name
    layout: dict[str, bytes] = {
        f"{name}-map.svg": derived.svg,
        f"{name}-lots.csv": derived.csv.encode("utf-8"),
        "map-styles.css": derived.css.encode("utf-8"),
        "index.html": derived.html.encode("utf-8"),
    }

    # Copy assets verbatim if they exist in the project
    for label, rel in _asset_paths(project).items():
        if not rel:
            continue
        src = project_root / rel
        if not src.exists():
            # Try relative to current public/ (existing project asset)
            alt = target / rel
            if alt.exists():
                src = alt
            else:
                continue
        layout[rel] = src.read_bytes()

    # Write staging files
    for rel, blob in layout.items():
        out = staging / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(blob)

    # Compute diff vs target
    files = _diff(target, staging, layout.keys())

    return PublishStaged(
        project_root=str(project_root),
        staging_dir=str(staging),
        target_dir=str(target),
        files=files,
    )


def commit(project: Project, project_root: Path, staged: PublishStaged) -> LastPublish:
    """Atomic-rename public.next/ → public/, backing up the previous public/."""
    target = Path(staged.target_dir)
    staging = Path(staged.staging_dir)

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir = project_root / ".mapsmith" / "backups" / ts
    backup_dir.parent.mkdir(parents=True, exist_ok=True)

    if project.target_layout == "flat":
        # We can't atomically swap project_root itself. Copy each derived file in,
        # backing up any prior version.
        for rel in [f"{project.name}-map.svg", f"{project.name}-lots.csv",
                    "map-styles.css", "index.html"]:
            dst = target / rel
            src = staging / rel
            if dst.exists():
                (backup_dir / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, backup_dir / rel)
            shutil.copy2(src, dst)
        shutil.rmtree(staging)
    else:
        # public-style: snapshot then atomic-rename
        if target.exists():
            shutil.move(str(target), str(backup_dir))
        shutil.move(str(staging), str(target))

    files: dict[str, dict] = {}
    for rel in [f"{project.name}-map.svg", f"{project.name}-lots.csv",
                "map-styles.css", "index.html"]:
        p = target / rel
        if p.exists():
            data = p.read_bytes()
            files[rel] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}

    last = LastPublish(
        at=datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        target_dir=project.target_layout,
        files=files,
        runtime_version="mapsmith@local",
    )
    return last


def _asset_paths(project: Project) -> dict[str, str | None]:
    return {
        "topo": project.assets.topo_svg,
        "logo": project.assets.logo_svg,
        "plat": project.assets.plat_png,
    }


def _diff(target: Path, staging: Path, rels) -> list[FileChange]:
    out: list[FileChange] = []
    for rel in rels:
        old = target / rel
        new = staging / rel
        if not new.exists():
            continue
        new_bytes = new.read_bytes()
        new_sha = hashlib.sha256(new_bytes).hexdigest()
        if not old.exists():
            out.append(FileChange(rel, "added",
                                  size_after=len(new_bytes), sha_after=new_sha))
            continue
        old_bytes = old.read_bytes()
        old_sha = hashlib.sha256(old_bytes).hexdigest()
        status = "unchanged" if old_sha == new_sha else "modified"
        out.append(FileChange(
            rel, status,
            size_before=len(old_bytes), size_after=len(new_bytes),
            sha_before=old_sha, sha_after=new_sha,
        ))
    # Files in target but not in staging → removed
    if target.exists():
        for p in target.iterdir():
            if p.is_file() and p.name not in rels and not p.name.startswith("."):
                # This phase doesn't touch files we don't manage; skip them.
                continue
    return out
