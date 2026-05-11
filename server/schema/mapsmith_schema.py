"""
mapsmith.json schema — canonical project state.

`Project` is the in-memory dataclass. `to_json()` / `from_json()` round-trip
through plain dicts. `schema_version` is asserted on read; future migrations live
in version.py.
"""
from __future__ import annotations

import dataclasses as dc
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1


@dataclass
class ViewBox:
    x: float = 0.0
    y: float = 0.0
    w: float = 1000.0
    h: float = 1000.0
    padding: float = 0.0


@dataclass
class Theme:
    css_vars: dict[str, Any] = field(default_factory=lambda: {
        "--glow-color": "#6a8a52",
        "--glow-opacity": 1,
        "--builder-gap": 2,
        "--builder-band": 3,
    })
    status_fills: dict[str, str] = field(default_factory=lambda: {
        "available": "#ccd9b8",
        "sold": "#e8c0b8",
        "reserved": "#e8dca0",
    })
    fonts: dict[str, str] = field(default_factory=lambda: {
        "primary": "'Jost', sans-serif",
    })


@dataclass
class Assets:
    topo_svg: str | None = None
    logo_svg: str | None = None
    plat_png: str | None = None
    h1_svg: str | None = None  # SVG used for the runtime header H1


@dataclass
class Overlay:
    matrix: list[float] = field(default_factory=lambda: [1, 0, 0, 1, 0, 0])
    anchor_points: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Overlays:
    plat: Overlay = field(default_factory=Overlay)
    topo: Overlay = field(default_factory=Overlay)


@dataclass
class ImportRule:
    match: dict[str, Any] = field(default_factory=dict)
    assign: dict[str, Any] = field(default_factory=dict)


@dataclass
class Shape:
    id: str
    type: str  # polygon | polyline | path | text | rect | circle
    geometry: dict[str, Any]
    enabled: bool = True
    source_id: str | None = None
    source_layer: str | None = None
    cls: str | None = None  # 'class' is a Python keyword
    lot_id: str | None = None
    label: str | None = None
    transform: str | None = None
    extra_attrs: dict[str, str] = field(default_factory=dict)


@dataclass
class Lot:
    lot_id: str
    lot_number: str = ""
    acres: str = ""
    status: str = "available"
    builder_ref: str | None = None
    label_offset: dict[str, float] = field(default_factory=lambda: {"dx": 0, "dy": 0})


@dataclass
class Builder:
    id: str
    name: str
    short: str = ""
    contact: str = ""
    address: str = ""
    phone: str = ""
    email: str = ""
    color: str = ""
    border: str = ""


@dataclass
class PendingLot:
    """A lot whose label position is known but whose polygon couldn't be auto-extracted.

    Carried alongside `shapes` so the canvas can render a marker at (x, y)
    prompting the user to draw the missing boundary. Coordinates are in
    the project's viewBox/survey space, same as Shape geometry.
    """
    lot_id: str
    x: float
    y: float
    source: str = "plat-ingest"   # who created the marker (free-text provenance)
    note: str = ""


@dataclass
class LastPublish:
    at: str = ""
    target_dir: str = "public"
    files: dict[str, dict[str, Any]] = field(default_factory=dict)
    runtime_version: str = ""


@dataclass
class Project:
    name: str
    display_name: str = ""
    short_name: str = ""
    schema_version: int = SCHEMA_VERSION
    target_layout: str = "public"  # "public" | "flat"
    created_at: str = ""
    updated_at: str = ""
    viewBox: ViewBox = field(default_factory=ViewBox)
    theme: Theme = field(default_factory=Theme)
    assets: Assets = field(default_factory=Assets)
    overlays: Overlays = field(default_factory=Overlays)
    import_rules: list[ImportRule] = field(default_factory=list)
    shapes: list[Shape] = field(default_factory=list)
    lots: list[Lot] = field(default_factory=list)
    builders: list[Builder] = field(default_factory=list)
    pending_lots: list[PendingLot] = field(default_factory=list)
    last_publish: LastPublish = field(default_factory=LastPublish)

    # ---------------- JSON I/O ----------------

    def to_json(self) -> dict[str, Any]:
        d = dc.asdict(self)
        # Rename Shape.cls → "class" in JSON for human readability.
        for s in d["shapes"]:
            s["class"] = s.pop("cls", None)
        return d

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Project":
        sv = data.get("schema_version", SCHEMA_VERSION)
        if sv != SCHEMA_VERSION:
            raise SchemaVersionError(
                f"mapsmith.json schema_version={sv}, expected {SCHEMA_VERSION}"
            )
        kwargs: dict[str, Any] = {
            "name": data["name"],
            "display_name": data.get("display_name", ""),
            "short_name": data.get("short_name", ""),
            "schema_version": sv,
            "target_layout": data.get("target_layout", "public"),
            "created_at": data.get("created_at", ""),
            "updated_at": data.get("updated_at", ""),
            "viewBox": ViewBox(**data.get("viewBox", {})),
            "theme": Theme(**data.get("theme", {})),
            "assets": Assets(**data.get("assets", {})),
            "overlays": Overlays(
                plat=Overlay(**data.get("overlays", {}).get("plat", {})),
                topo=Overlay(**data.get("overlays", {}).get("topo", {})),
            ),
            "import_rules": [ImportRule(**r) for r in data.get("import_rules", [])],
            "shapes": [_shape_from_json(s) for s in data.get("shapes", [])],
            "lots": [Lot(**l) for l in data.get("lots", [])],
            "builders": [Builder(**b) for b in data.get("builders", [])],
            "pending_lots": [PendingLot(**p) for p in data.get("pending_lots", [])],
            "last_publish": LastPublish(**data.get("last_publish", {})),
        }
        return cls(**kwargs)


def _shape_from_json(s: dict[str, Any]) -> Shape:
    s = dict(s)
    cls = s.pop("class", None)
    return Shape(
        id=s["id"],
        type=s["type"],
        geometry=s.get("geometry", {}),
        enabled=s.get("enabled", True),
        source_id=s.get("source_id"),
        source_layer=s.get("source_layer"),
        cls=cls,
        lot_id=s.get("lot_id"),
        label=s.get("label"),
        transform=s.get("transform"),
        extra_attrs=s.get("extra_attrs", {}),
    )


class SchemaVersionError(ValueError):
    pass


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def load(path: Path) -> Project:
    return Project.from_json(json.loads(path.read_text(encoding="utf-8")))


def save(project: Project, path: Path) -> None:
    project.updated_at = now_utc()
    path.write_text(
        json.dumps(project.to_json(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
