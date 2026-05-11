"""
Affine fit between PDF page coordinates and DXF survey coordinates.

The PDF and the DXF agree on lot numbers but disagree on:
  - units (PDF: points; DXF: survey feet)
  - origin (each PDF page is its own coord system)
  - Y axis direction (PDF Y grows down; DXF survey Y grows up)
  - rotation (the plat is usually printed with north up; the survey may not
    be — and matchline sheets crop to a sub-region)

A 2D similarity (uniform scale + rotation + translation) is enough for any
plat sheet that hasn't been distorted in printing — we don't need a full
6-parameter affine for non-uniform scaling. We solve the similarity in
closed form (Umeyama 1991) which is faster and more stable than least-squares
for skew, but still allows reflection (the Y-flip).
"""
from __future__ import annotations

from dataclasses import dataclass

from shapely.affinity import affine_transform
from shapely.geometry.base import BaseGeometry


@dataclass
class AffineTransform:
    """2D affine: x' = a*x + b*y + c;  y' = d*x + e*y + f.

    Shapely's `affine_transform` takes coefficients in the order
    [a, b, d, e, c, f]; `as_shapely_matrix()` returns that ordering.
    """
    a: float
    b: float
    c: float
    d: float
    e: float
    f: float

    def apply(self, x: float, y: float) -> tuple[float, float]:
        return (self.a * x + self.b * y + self.c,
                self.d * x + self.e * y + self.f)

    def as_shapely_matrix(self) -> list[float]:
        return [self.a, self.b, self.d, self.e, self.c, self.f]

    def transform_geom(self, geom: BaseGeometry) -> BaseGeometry:
        return affine_transform(geom, self.as_shapely_matrix())

    def inverse(self) -> "AffineTransform":
        """Closed-form inverse of a 2D affine."""
        det = self.a * self.e - self.b * self.d
        if abs(det) < 1e-15:
            raise ValueError("transform is degenerate (zero determinant)")
        inv_a = self.e / det
        inv_b = -self.b / det
        inv_d = -self.d / det
        inv_e = self.a / det
        inv_c = -(inv_a * self.c + inv_b * self.f)
        inv_f = -(inv_d * self.c + inv_e * self.f)
        return AffineTransform(a=inv_a, b=inv_b, c=inv_c, d=inv_d, e=inv_e, f=inv_f)


def fit_affine(
    src: list[tuple[float, float]],
    dst: list[tuple[float, float]],
    *,
    allow_reflection: bool = True,
) -> AffineTransform:
    """Best-fit similarity transform mapping `src` → `dst`.

    Uses Umeyama's closed-form solution. Needs ≥2 correspondences for a
    similarity fit, ≥3 to be over-determined and meaningful. Reflection is
    allowed by default because PDF→DXF flips Y.

    Raises ValueError if fewer than 2 points or both clouds are degenerate.
    """
    if len(src) != len(dst):
        raise ValueError("src and dst must have the same length")
    if len(src) < 2:
        raise ValueError("need at least 2 correspondences")

    # Means
    n = len(src)
    sx = sum(p[0] for p in src) / n
    sy = sum(p[1] for p in src) / n
    dx = sum(p[0] for p in dst) / n
    dy = sum(p[1] for p in dst) / n

    # Centred
    src_c = [(p[0] - sx, p[1] - sy) for p in src]
    dst_c = [(p[0] - dx, p[1] - dy) for p in dst]

    # Variance and cross-covariance (2D Umeyama)
    var_src = sum(p[0] ** 2 + p[1] ** 2 for p in src_c) / n
    if var_src <= 1e-12:
        raise ValueError("source points are degenerate (zero variance)")
    cov00 = sum(s[0] * d[0] for s, d in zip(src_c, dst_c)) / n
    cov01 = sum(s[0] * d[1] for s, d in zip(src_c, dst_c)) / n
    cov10 = sum(s[1] * d[0] for s, d in zip(src_c, dst_c)) / n
    cov11 = sum(s[1] * d[1] for s, d in zip(src_c, dst_c)) / n

    # SVD of the 2×2 cross-cov via the closed-form for 2D
    # H = U S V^T where det(R) determines reflection
    # Reduce to determinant test
    det = cov00 * cov11 - cov01 * cov10
    # Frobenius for trace S
    # Trace(S) = sqrt((cov00+cov11)^2 + (cov01-cov10)^2 - ((cov00-cov11)^2 + (cov01+cov10)^2) ... )
    # Simpler: solve for rotation angle θ that aligns src_c with dst_c.
    # For 2D similarity:
    #   tan(θ) = (cov01 − cov10) / (cov00 + cov11)   (no reflection)
    #   tan(θ) = (cov01 + cov10) / (cov00 − cov11)   (with reflection)
    import math
    # Pick whichever case minimises residual
    def build(theta: float, reflect: bool):
        cos_t = math.cos(theta); sin_t = math.sin(theta)
        if reflect:
            # Reflection across x then rotate
            R = [[cos_t, sin_t], [sin_t, -cos_t]]
        else:
            R = [[cos_t, -sin_t], [sin_t, cos_t]]
        # scale = sum(d ⋅ R s) / var_src
        num = 0.0
        for s, d in zip(src_c, dst_c):
            rx = R[0][0] * s[0] + R[0][1] * s[1]
            ry = R[1][0] * s[0] + R[1][1] * s[1]
            num += d[0] * rx + d[1] * ry
        scale = num / (n * var_src)
        a = scale * R[0][0]; b = scale * R[0][1]
        d_ = scale * R[1][0]; e_ = scale * R[1][1]
        c = dx - a * sx - b * sy
        f = dy - d_ * sx - e_ * sy
        T = AffineTransform(a=a, b=b, c=c, d=d_, e=e_, f=f)
        # residual
        res = 0.0
        for sp, dp in zip(src, dst):
            tx, ty = T.apply(sp[0], sp[1])
            res += (tx - dp[0]) ** 2 + (ty - dp[1]) ** 2
        return T, res

    candidates = []
    # No reflection
    if abs(cov00 + cov11) > 1e-12 or abs(cov01 - cov10) > 1e-12:
        theta = math.atan2(cov01 - cov10, cov00 + cov11)
        candidates.append(build(theta, reflect=False))
    if allow_reflection and (abs(cov00 - cov11) > 1e-12 or abs(cov01 + cov10) > 1e-12):
        theta = math.atan2(cov01 + cov10, cov00 - cov11)
        candidates.append(build(theta, reflect=True))
    if not candidates:
        raise ValueError("could not fit transform — are the point clouds collinear?")
    candidates.sort(key=lambda x: x[1])
    return candidates[0][0]


def residuals(
    transform: AffineTransform,
    src: list[tuple[float, float]],
    dst: list[tuple[float, float]],
) -> list[float]:
    """Per-point residual distance after applying `transform` to `src`."""
    out = []
    for sp, dp in zip(src, dst):
        tx, ty = transform.apply(sp[0], sp[1])
        d = ((tx - dp[0]) ** 2 + (ty - dp[1]) ** 2) ** 0.5
        out.append(d)
    return out


def fit_affine_ransac(
    src: list[tuple[float, float]],
    dst: list[tuple[float, float]],
    *,
    inlier_threshold: float = 30.0,
    iterations: int = 200,
    min_inliers: int = 4,
    seed: int = 0,
) -> tuple[AffineTransform, list[bool]]:
    """RANSAC similarity fit. Returns (transform, inlier_mask).

    OCR'd lot-number correspondences are noisy: a "1" may actually be a
    dimension callout, "175" can appear duplicated where the surveyor
    drew the bearing twice, etc. Most of those land at positions that
    are inconsistent with the true PDF→survey transform.

    RANSAC repeatedly samples a minimal set (here: 3 correspondences),
    fits a similarity, and counts how many of *all* correspondences
    are within `inlier_threshold` survey-feet of the predicted point.
    The transform with the most inliers wins; we then re-fit on those
    inliers for stability.
    """
    import random
    n = len(src)
    if n != len(dst):
        raise ValueError("src and dst must have the same length")
    if n < 3:
        # Not enough points for a robust fit — fall back to a plain LS fit.
        T = fit_affine(src, dst)
        rs = residuals(T, src, dst)
        return T, [r <= inlier_threshold for r in rs]

    rng = random.Random(seed)
    best_inliers: list[bool] = []
    best_count = 0
    best_T: AffineTransform | None = None
    indices = list(range(n))

    for _ in range(iterations):
        sample_idx = rng.sample(indices, 3)
        try:
            T = fit_affine(
                [src[i] for i in sample_idx],
                [dst[i] for i in sample_idx],
            )
        except ValueError:
            continue
        rs = residuals(T, src, dst)
        mask = [r <= inlier_threshold for r in rs]
        cnt = sum(mask)
        if cnt > best_count:
            best_count = cnt
            best_inliers = mask
            best_T = T

    if best_T is None or best_count < min_inliers:
        # No good consensus; return a plain LS fit and let the caller decide.
        T = fit_affine(src, dst)
        rs = residuals(T, src, dst)
        return T, [r <= inlier_threshold for r in rs]

    # Re-fit on inliers
    inlier_src = [src[i] for i, ok in enumerate(best_inliers) if ok]
    inlier_dst = [dst[i] for i, ok in enumerate(best_inliers) if ok]
    refined = fit_affine(inlier_src, inlier_dst)
    rs = residuals(refined, src, dst)
    final_mask = [r <= inlier_threshold for r in rs]
    return refined, final_mask
