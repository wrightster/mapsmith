"""
CLI: run the plat-ingest pipeline against a project directory and write the
result to its mapsmith.json.

If --project points at a folder that doesn't have a mapsmith.json yet, a
minimal one is created with `name` derived from the folder name.

Re-running is idempotent — existing lot shapes from a prior ingest are
replaced. The user's other shapes (roads, easements, etc.) are preserved.

Usage:
    python scripts/ingest-to-project.py <pdf> <dxf> --project <project-dir>
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server.ingest import ingest_plat, apply_ingest_to_project  # noqa: E402
from server.schema.mapsmith_schema import Project, load as load_project, save as save_project, now_utc  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf", type=Path)
    ap.add_argument("dxf", type=Path)
    ap.add_argument("--project", type=Path, required=True,
                    help="Target project directory (will be created if missing)")
    ap.add_argument("--ocr-dpi", type=int, default=300)
    ap.add_argument("--min-stroke", type=float, default=0.9)
    ap.add_argument("--snap", type=float, default=0.6)
    args = ap.parse_args()

    proj_dir = args.project.resolve()
    proj_dir.mkdir(parents=True, exist_ok=True)
    json_path = proj_dir / "mapsmith.json"

    if json_path.exists():
        project = load_project(json_path)
        print(f"Loaded existing project {project.name}")
    else:
        project = Project(name=proj_dir.name, display_name=proj_dir.name.replace("-", " ").title())
        project.created_at = now_utc()
        print(f"Created new project {project.name} at {proj_dir}")

    print(f"\nIngesting {args.pdf.name} + {args.dxf.name}...")
    result = ingest_plat(
        pdf_path=args.pdf,
        dxf_path=args.dxf,
        min_stroke_width=args.min_stroke,
        snap_radius=args.snap,
        ocr_dpi=args.ocr_dpi,
    )
    summary = apply_ingest_to_project(project, result)

    save_project(project, json_path)
    print(f"\nSaved {json_path}")
    print(f"  matched lots:      {summary['matched_lots']}")
    print(f"  pending lots:      {summary['pending_lots']}")
    print(f"  shapes added:      {summary['shapes_added']}")
    print(f"  lot records added: {summary['lots_added']}")
    print(f"  viewBox: ({project.viewBox.x:.1f}, {project.viewBox.y:.1f}) "
          f"{project.viewBox.w:.1f}×{project.viewBox.h:.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
