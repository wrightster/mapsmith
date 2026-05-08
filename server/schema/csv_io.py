"""
12-column lots CSV strict reader/writer.

The runtime's parseCSV() depends on this exact column ordering. Treat EXACT_HEADER
as a contract — bumping it requires synchronized changes to runtime/index.html.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import Iterable

EXACT_HEADER: tuple[str, ...] = (
    "lot_id",
    "lot_number",
    "acres",
    "status",
    "builder_name",
    "builder_short",
    "builder_contact",
    "builder_address",
    "builder_phone",
    "builder_email",
    "builder_color",
    "builder_border",
)

VALID_STATUSES = frozenset({"available", "sold", "reserved"})


@dataclass
class LotRow:
    lot_id: str
    lot_number: str = ""
    acres: str = ""
    status: str = "available"
    builder_name: str = ""
    builder_short: str = ""
    builder_contact: str = ""
    builder_address: str = ""
    builder_phone: str = ""
    builder_email: str = ""
    builder_color: str = ""
    builder_border: str = ""


@dataclass
class Builder:
    """Normalized builder, dedup'd by builder_name on read."""
    name: str
    short: str = ""
    contact: str = ""
    address: str = ""
    phone: str = ""
    email: str = ""
    color: str = ""
    border: str = ""
    lots: list[str] = field(default_factory=list)


@dataclass
class LotsCSV:
    rows: list[LotRow] = field(default_factory=list)
    builders: list[Builder] = field(default_factory=list)


class CSVError(ValueError):
    pass


def read(text: str) -> LotsCSV:
    """Parse a 12-column lots CSV into rows + dedup'd builders.

    Raises CSVError if the header is not EXACT_HEADER.
    """
    reader = csv.reader(io.StringIO(text))
    try:
        header = tuple(next(reader))
    except StopIteration:
        raise CSVError("CSV is empty")

    if header != EXACT_HEADER:
        raise CSVError(
            f"unexpected CSV header.\n  got:      {header}\n  expected: {EXACT_HEADER}"
        )

    rows: list[LotRow] = []
    builders_by_name: dict[str, Builder] = {}

    for line_no, raw in enumerate(reader, start=2):
        if not raw or all(not c for c in raw):
            continue
        if len(raw) < len(EXACT_HEADER):
            raw = list(raw) + [""] * (len(EXACT_HEADER) - len(raw))
        if len(raw) > len(EXACT_HEADER):
            raise CSVError(f"row {line_no}: too many columns ({len(raw)} > {len(EXACT_HEADER)})")
        row = LotRow(*raw[: len(EXACT_HEADER)])

        if row.status and row.status not in VALID_STATUSES:
            raise CSVError(f"row {line_no}: invalid status {row.status!r}")
        rows.append(row)

        if row.builder_name and row.builder_name not in builders_by_name:
            builders_by_name[row.builder_name] = Builder(
                name=row.builder_name,
                short=row.builder_short,
                contact=row.builder_contact,
                address=row.builder_address,
                phone=row.builder_phone,
                email=row.builder_email,
                color=row.builder_color,
                border=row.builder_border,
            )
        if row.builder_name:
            builders_by_name[row.builder_name].lots.append(row.lot_id)

    return LotsCSV(rows=rows, builders=list(builders_by_name.values()))


def write(rows: Iterable[LotRow]) -> str:
    """Serialize rows into a 12-column CSV with EXACT_HEADER."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(EXACT_HEADER)
    for r in rows:
        writer.writerow(
            [
                r.lot_id,
                r.lot_number,
                r.acres,
                r.status,
                r.builder_name,
                r.builder_short,
                r.builder_contact,
                r.builder_address,
                r.builder_phone,
                r.builder_email,
                r.builder_color,
                r.builder_border,
            ]
        )
    return buf.getvalue()
