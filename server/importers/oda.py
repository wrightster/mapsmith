"""
DWG → DXF via the ODA File Converter (free, headless).

ODAFileConverter takes a directory, not a single file. We round-trip via a
tempdir: write the DWG in, run the converter, read the DXF out.

CLI signature (positional):
    ODAFileConverter <input_dir> <output_dir> <output_version> <output_type> <recurse> <audit> [<input_filter>]

Returns the DXF bytes. Raises ODAUnavailable if the converter isn't installed
(SPA surfaces this as a 422 with install instructions).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


class ODAUnavailable(RuntimeError):
    """Raised when the ODA File Converter binary cannot be located."""


# macOS install: https://www.opendesign.com/guestfiles/oda_file_converter
_KNOWN_MACOS_PATHS = [
    "/Applications/ODAFileConverter.app/Contents/MacOS/ODAFileConverter",
]
_KNOWN_LINUX_PATHS = [
    "/usr/bin/ODAFileConverter",
    "/usr/local/bin/ODAFileConverter",
]


def find_converter() -> str:
    """Three-strike binary detection. Returns absolute path or raises."""
    env = os.environ.get("ODA_CONVERTER")
    if env and Path(env).exists():
        return env

    on_path = shutil.which("ODAFileConverter") or shutil.which("oda_file_converter")
    if on_path:
        return on_path

    candidates = _KNOWN_MACOS_PATHS if sys.platform == "darwin" else _KNOWN_LINUX_PATHS
    for p in candidates:
        if Path(p).exists():
            return p

    raise ODAUnavailable(
        "ODA File Converter not found. Install from "
        "https://www.opendesign.com/guestfiles/oda_file_converter "
        "or set the ODA_CONVERTER env var to its absolute path."
    )


def dwg_to_dxf(dwg_bytes: bytes, *, output_version: str = "ACAD2018") -> bytes:
    """Convert a DWG blob to DXF bytes via ODA File Converter."""
    converter = find_converter()
    with tempfile.TemporaryDirectory(prefix="mapsmith-oda-") as tmp:
        tmpdir = Path(tmp)
        in_dir = tmpdir / "in"
        out_dir = tmpdir / "out"
        in_dir.mkdir()
        out_dir.mkdir()
        in_file = in_dir / "input.dwg"
        in_file.write_bytes(dwg_bytes)

        proc = subprocess.run(
            [
                converter,
                str(in_dir),
                str(out_dir),
                output_version,
                "DXF",
                "0",      # recurse
                "1",      # audit
            ],
            capture_output=True, text=True, timeout=300,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"ODA File Converter exited {proc.returncode}: {proc.stderr.strip() or proc.stdout.strip()}"
            )

        out_file = out_dir / "input.dxf"
        if not out_file.exists():
            raise RuntimeError(
                f"ODA didn't produce {out_file}. stderr: {proc.stderr.strip()}"
            )
        return out_file.read_bytes()
