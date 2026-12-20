# -*- coding: utf-8 -*-
"""Offline tests for straight-wall / orthogonal building outline regularization."""
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cassmap.detect.regularize import regularize_building_polygon  # noqa: E402


def jagged_rectangle(width=30.0, height=20.0, step=2.0, noise=0.35):
    pts = []
    # bottom (left -> right)
    x = 0.0
    i = 0
    while x < width:
        pts.append((x, noise if i % 2 else 0.0)); x += step; i += 1
    # right (bottom -> top)
    y = 0.0; i = 0
    while y < height:
        pts.append((width + (noise if i % 2 else 0.0), y)); y += step; i += 1
    # top (right -> left)
    x = width; i = 0
    while x > 0:
        pts.append((x, height + (noise if i % 2 else 0.0))); x -= step; i += 1
    # left (top -> bottom)
    y = height; i = 0
    while y > 0:
        pts.append((noise if i % 2 else 0.0, y)); y -= step; i += 1
    return pts


def interior_angles(points):
    pts = np.asarray(points, dtype=np.float64)
    out = []
    for i in range(len(pts)):
        a = pts[i - 1] - pts[i]
        b = pts[(i + 1) % len(pts)] - pts[i]
        cosv = float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-15))
        out.append(math.degrees(math.acos(max(-1.0, min(1.0, cosv)))))
    return out


def main():
    raw = jagged_rectangle()
    out, stats = regularize_building_polygon(raw, coarse_eps_m=3.0,
                                             ortho_tol_deg=20.0,
                                             min_orientation_segment_m=2.0)
    assert stats["status"] == "ok", stats
    assert stats["final_vertices"] == 4, stats
    assert stats["snapped_edges"] == 4, stats
    area = abs(0.5 * sum(out[i, 0] * out[(i + 1) % len(out), 1]
                         - out[(i + 1) % len(out), 0] * out[i, 1]
                         for i in range(len(out))))
    assert abs(area - 600.0) <= 30.0, (area, stats)
    for ang in interior_angles(out):
        assert abs(ang - 90.0) <= 1.0, (ang, out.tolist())

    # A true non-orthogonal parallelogram (60/120 degrees) must not be forced
    # into a rectangle when the orthogonal tolerance is small.
    parallelogram = [(0, 0), (20, 0), (25, 8.660254), (5, 8.660254)]
    pout, pstats = regularize_building_polygon(parallelogram, coarse_eps_m=0.5,
                                               ortho_tol_deg=10.0,
                                               min_orientation_segment_m=1.0)
    assert pstats["status"] == "ok", pstats
    assert any(abs(a - 90.0) > 20.0 for a in interior_angles(pout)), pout.tolist()

    print("MAP_BUILDING_REGULARIZE_OFFLINE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
