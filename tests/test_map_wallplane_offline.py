# -*- coding: utf-8 -*-
"""Offline synthetic wall-plane building reconstruction test."""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cassmap.detect.wallplane import refine_building_features_wallplane  # noqa: E402


def wall_triangles(points):
    centers = []
    normals = []
    areas = []
    vertices = []
    for i in range(len(points)):
        a = np.asarray(points[i], float)
        b = np.asarray(points[(i + 1) % len(points)], float)
        u = (b - a) / np.linalg.norm(b - a)
        normal = np.array([-u[1], u[0], 0.0], float)
        if normal[1] < 0 or (abs(normal[1]) < 1e-9 and normal[0] < 0):
            normal = -normal
        for t in np.linspace(0.05, 0.95, 20):
            c = a + (b - a) * float(t)
            centers.append([c[0], c[1], 5.0])
            normals.append(normal.tolist())
            areas.append(5.0)
            p0 = c - u * 0.3
            p1 = c + u * 0.3
            vertices.append([[p0[0], p0[1], 0.0], [p1[0], p1[1], 0.0],
                             [c[0], c[1], 5.0]])
    return {
        "centers": np.asarray(centers, float),
        "normals": np.asarray(normals, float),
        "areas": np.asarray(areas, float),
        "vertices": np.asarray(vertices, float),
    }


def merge_tris(*parts):
    return {k: np.concatenate([p[k] for p in parts], axis=0)
            for k in ("centers", "normals", "areas", "vertices")}


def plan_for_holes(result):
    from cassmap import rules, write_cass
    profile = rules.load_profile(ROOT / "cassmap" / "profiles" / "drawing_production_3d_v1.json")
    return write_cass.plan_features(profile, [result], labels=False)


def main():
    points = [[0.0, 0.0], [20.0, 0.0], [20.0, 10.0], [0.0, 10.0]]
    feature = {
        "id": "B0001",
        "class": "building",
        "confidence": 1.0,
        "geometry": {"type": "polygon", "points": points},
        "area_m2": 200.0,
        "attributes": {},
    }
    out = refine_building_features_wallplane([feature], wall_triangles(points),
                                              min_area_m2=10.0, min_height_m=1.5)
    result = out[0]
    wp = result["attributes"].get("wall_plane", {})
    assert wp.get("status") == "ok", wp
    assert not wp.get("fallback_edges"), wp
    new = np.asarray(result["geometry"]["points"], float)
    assert np.allclose(new, np.asarray(points, float), atol=0.2), new
    assert abs(result["area_m2"] - 200.0) < 5.0, result["area_m2"]

    # Courtyard building: keep an inner ring and plan it as a closed hole.
    outer = [[0.0, 0.0], [40.0, 0.0], [40.0, 20.0], [0.0, 20.0]]
    hole = [[15.0, 7.0], [25.0, 7.0], [25.0, 13.0], [15.0, 13.0]]
    courtyard = {
        "id": "B0002",
        "class": "building",
        "confidence": 1.0,
        "geometry": {"type": "polygon", "points": outer, "holes": [hole]},
        "area_m2": 800.0,
        "attributes": {},
    }
    out2 = refine_building_features_wallplane(
        [courtyard], merge_tris(wall_triangles(outer), wall_triangles(hole)),
        min_area_m2=10.0, min_height_m=1.5,
    )
    result2 = out2[0]
    wp2 = result2["attributes"].get("wall_plane", {})
    assert wp2.get("status") == "ok", wp2
    assert not wp2.get("fallback_edges") and not wp2.get("fallback_holes"), wp2
    holes2 = result2["geometry"].get("holes") or []
    assert len(holes2) == 1, result2["geometry"]
    assert np.allclose(np.asarray(holes2[0], float), np.asarray(hole, float), atol=0.2), holes2
    plan = plan_for_holes(result2)
    assert plan["feature_count"] == 1 and plan["draw_item_count"] == 2, plan
    assert plan["hole_count"] == 1, plan
    assert any(item.get("is_hole") and item.get("closed") for item in plan["items"]), plan
    print("MAP_WALLPLANE_OFFLINE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
