"""ViewBox math + bbox helpers."""
from __future__ import annotations

from server.schema.mapsmith_schema import ViewBox


def fit_to_shapes(bboxes: list[tuple[float, float, float, float] | None], padding: float = 0) -> ViewBox:
    """Compute a viewBox enclosing every supplied bbox, with optional padding."""
    valid = [b for b in bboxes if b]
    if not valid:
        return ViewBox()
    xs1 = min(b[0] for b in valid)
    ys1 = min(b[1] for b in valid)
    xs2 = max(b[0] + b[2] for b in valid)
    ys2 = max(b[1] + b[3] for b in valid)
    return ViewBox(
        x=xs1 - padding,
        y=ys1 - padding,
        w=(xs2 - xs1) + 2 * padding,
        h=(ys2 - ys1) + 2 * padding,
    )


def to_string(vb: ViewBox) -> str:
    return f"{_fmt(vb.x)} {_fmt(vb.y)} {_fmt(vb.w)} {_fmt(vb.h)}"


def _fmt(n: float) -> str:
    if abs(n - round(n)) < 1e-9:
        return str(int(round(n)))
    return f"{n:.6g}"
