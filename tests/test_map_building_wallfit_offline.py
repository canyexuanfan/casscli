# -*- coding: utf-8 -*-
"""Offline test: a building edge snaps to a synthetic vertical wall-plane point cloud."""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cassmap.detect.wallfit import refine_building_features  # noqa: E402


def wall_points_around_rect(xmin, ymin, xmax, ymax, z=5.0, step=0.5):
    pts = []
    xs = np.arange(xmin, xmax + 1e-6, step)
    ys = np.arange(ymin, ymax + 1e-6, step)
    for x in xs:
        pts.append((x, ymin, z)); pts.append((x, ymax, z))
    for y in ys:
        pts.append((xmin, y, z)); pts.append((xmax, y, z))
    return np.asarray(pts, dtype=float)


def main():
    feature = {
        "id": "B0001", "class": "building",
        "geometry": {"type": "polygon", "points": [[0, 0], [20, 0], [20, 10], [0, 10]]},
        "attributes": {"ring_median_z": 0.0, "roof_median_z": 10.0},
    }
    # True walls lie 0.4 m outside the rough footprint on every side.
    walls = wall_points_around_rect(-0.4, -0.4, 20.4, 10.4)
    out = refine_building_features([feature], walls)
    f = out[0]
    assert f["attributes"]["wall_refinement"]["status"] == "ok", f
    assert f["attributes"]["wall_refinement"]["edges_refined"] == 4, f
    assert abs(float(f["area_m2"]) - 224.64) < 1.0, f
    pts = np.asarray(f["geometry"]["points"])
    assert float(pts[:, 0].min()) < -0.3 and float(pts[:, 0].max()) > 20.3, pts
    assert float(pts[:, 1].min()) < -0.3 and float(pts[:, 1].max()) > 10.3, pts
    print("MAP_BUILDING_WALLFIT_OFFLINE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
