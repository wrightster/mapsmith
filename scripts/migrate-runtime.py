#!/usr/bin/env python3
"""
One-time migration: copy preserve-west-map/public/{index.html,map-styles.css}
into mapsmith/runtime/, then make mapsmith/runtime/ the canonical source going forward.

After this runs, edits to the runtime happen in mapsmith/runtime/, and
`mapsmith publish` flows them back into subdivision repos' public/ folders.

Re-run is safe: it overwrites mapsmith/runtime/{index.html,map-styles.css}
and refreshes runtime/SOURCE.txt with the current upstream git SHA.
"""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UPSTREAM = ROOT.parent / "preserve-west-map" / "public"
TARGET = ROOT / "runtime"

FILES = ["index.html", "map-styles.css"]


def upstream_sha() -> str:
    try:
        sha = subprocess.check_output(
            ["git", "-C", str(UPSTREAM.parent), "rev-parse", "HEAD"],
            stderr=subprocess.DEVNULL,
        ).decode().strip()
        return sha
    except Exception:
        return "unknown"


def main() -> int:
    if not UPSTREAM.is_dir():
        print(f"error: upstream not found: {UPSTREAM}", file=sys.stderr)
        return 1
    TARGET.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        src = UPSTREAM / name
        dst = TARGET / name
        if not src.is_file():
            print(f"error: missing {src}", file=sys.stderr)
            return 1
        shutil.copy2(src, dst)
        print(f"  {src} → {dst}")
    sha = upstream_sha()
    (TARGET / "SOURCE.txt").write_text(
        f"copied from {UPSTREAM} @ {sha}\n"
        "After this migration, edit runtime/ files directly; `mapsmith publish` flows them out.\n"
    )
    print(f"upstream sha: {sha}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
