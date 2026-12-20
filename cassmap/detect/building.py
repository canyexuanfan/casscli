# -*- coding: utf-8 -*-
"""Automatic building-footprint candidates from a DOM + DSM pair.

Roofs are found by bright/low-saturation DOM pixels, cleaned with morphology,
then accepted when the DSM inside the component is elevated above the DSM ring
around it. This is deliberately heuristic and reports its height/area evidence.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from .common import RasterStore
from .regularize import regularize_building_polygon


def _odd(value: float, minimum: int = 3) -> int:
    k = max(minimum, int(round(value)))
    return k if k % 2 else k + 1


def _kernel(m: float, res: float, minimum: int = 3):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_odd(m / res, minimum),) * 2)


def _area_m2(points) -> float:
    s = 0.0
    n = len(points)
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) * 0.5


def detect_buildings(store: RasterStore, profile: dict, *,
                     min_confidence: float = 0.0,
                     max_features: int | None = None) -> list[dict]:
    """Return building candidates with world-coordinate polygon geometries."""
    cfg = ((profile.get("detection", {}) or {}).get("building", {}) or {})
    roof = cfg.get("roof_hsv", {}) or {}
    v_min = float(roof.get("value_min", 175))
    s_max = float(roof.get("saturation_max", 55))
    morph_m = float(cfg.get("morphology_m", 2.2))
    min_area_m2 = float(cfg.get("min_area_m2", 80.0))
    simplify_m = float(cfg.get("simplify_m", 0.35))
    ring_width_m = float(cfg.get("ring_width_m", 2.0))
    min_height_m = float(cfg.get("min_height_above_ring_m", 2.0))
    min_hole_area_m2 = float(cfg.get("min_hole_area_m2", 50.0))
    limit = int(max_features if max_features is not None else cfg.get("max_features", 500))
    if limit <= 0:
        return []
    reg_cfg = cfg.get("regularization", {}) or {}
    reg_enabled = bool(reg_cfg.get("enabled", True))
    reg_eps_m = float(reg_cfg.get("coarse_eps_m", 5.0))
    reg_tol_deg = float(reg_cfg.get("ortho_tolerance_deg", 20.0))
    reg_min_segment_m = float(reg_cfg.get("min_orientation_segment_m", 2.0))
    reg_orthogonal = bool(reg_cfg.get("orthogonalize", True))
    wall_cfg = cfg.get("wall_refinement", {}) or {}
    wall_enabled = bool(wall_cfg.get("enabled", False))
    plane_cfg = cfg.get("wall_plane", {}) or {}
    plane_enabled = bool(plane_cfg.get("enabled", False))
    res = store.resolution

    hsv = cv2.cvtColor(store.dom, cv2.COLOR_RGB2HSV)
    _h, s, v = cv2.split(hsv)
    raw = ((v >= v_min) & (s <= s_max) & store.valid).astype(np.uint8) * 255

    # Fill tiny roof breaks, then drop isolated bright specks.
    raw = cv2.morphologyEx(raw, cv2.MORPH_CLOSE, _kernel(1.0, res))
    raw = cv2.morphologyEx(raw, cv2.MORPH_OPEN, _kernel(0.4, res))
    if cv2.countNonZero(raw) == 0:
        return []
    n, labels, stats, _ = cv2.connectedComponentsWithStats(raw, 8)

    min_area_px = min_area_m2 / (res * res)
    pre_area_px = max(4.0, min_area_px * 0.15)
    clean_kernel = _kernel(morph_m, res)
    ring_kernel = _kernel(ring_width_m, res)
    eps = max(1.0, simplify_m / res)

    features: list[dict] = []
    for i in range(1, n):
        if int(stats[i, cv2.CC_STAT_AREA]) < pre_area_px:
            continue
        comp = (labels == i).astype(np.uint8) * 255
        clean = cv2.morphologyEx(comp, cv2.MORPH_CLOSE, clean_kernel)
        clean = cv2.morphologyEx(clean, cv2.MORPH_OPEN, clean_kernel)
        if cv2.countNonZero(clean) == 0:
            continue
        contours, hierarchy = cv2.findContours(clean, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        if not contours:
            continue
        if hierarchy is None:
            continue
        outer_indices = [ci for ci in range(len(contours)) if hierarchy[0][ci][3] == -1]
        if not outer_indices:
            continue
        outer_index = max(outer_indices, key=lambda ci: cv2.contourArea(contours[ci]))
        cnt = contours[outer_index]
        hole_indices = [ci for ci in range(len(contours)) if hierarchy[0][ci][3] == outer_index]
        area_px = float(cv2.contourArea(cnt))
        area_m2 = area_px * res * res
        if area_m2 < min_area_m2:
            continue
        inside = clean > 0
        if not inside.any():
            continue
        dilated = cv2.dilate(clean, ring_kernel)
        ring = (dilated > 0) & (~inside) & store.valid
        if int(ring.sum()) < 10:
            continue
        inside_vals = store.dsm[inside & store.valid]
        ring_vals = store.dsm[ring]
        if inside_vals.size == 0 or ring_vals.size == 0:
            continue
        inside_med = float(np.median(inside_vals))
        ring_med = float(np.median(ring_vals))
        height_diff = inside_med - ring_med
        if height_diff < min_height_m:
            continue
        ap = cv2.approxPolyDP(cnt, eps, True).reshape(-1, 2)
        if len(ap) < 3:
            continue
        raw_points = [
            [store.west + float(x) * res,
             store.north - float(y) * res]
            for x, y in ap
        ]
        touches_border = bool(
            np.any(ap[:, 0] <= 0) or np.any(ap[:, 1] <= 0)
            or np.any(ap[:, 0] >= store.width - 1) or np.any(ap[:, 1] >= store.height - 1)
        )
        reg_stats = {"status": "disabled", "original_vertices": len(raw_points)}
        if reg_enabled:
            reg_points, reg_stats = regularize_building_polygon(
                raw_points,
                coarse_eps_m=reg_eps_m,
                ortho_tol_deg=reg_tol_deg,
                min_orientation_segment_m=reg_min_segment_m,
                use_orthogonal=reg_orthogonal,
            )
            raw_points = reg_points.tolist() if hasattr(reg_points, "tolist") else reg_points
        points = [[round(float(x), 2), round(float(y), 2)] for x, y in raw_points]
        holes: list[list[list[float]]] = []
        hole_areas: list[float] = []
        for hi in hole_indices:
            hcnt = contours[hi]
            h_area_m2 = float(cv2.contourArea(hcnt)) * res * res
            if h_area_m2 < min_hole_area_m2:
                continue
            hap = cv2.approxPolyDP(hcnt, eps, True).reshape(-1, 2)
            if len(hap) < 3:
                continue
            raw_hole = [
                [store.west + float(x) * res,
                 store.north - float(y) * res]
                for x, y in hap
            ]
            if reg_enabled:
                try:
                    reg_hole, _hole_stats = regularize_building_polygon(
                        raw_hole,
                        coarse_eps_m=reg_eps_m,
                        ortho_tol_deg=reg_tol_deg,
                        min_orientation_segment_m=reg_min_segment_m,
                        use_orthogonal=reg_orthogonal,
                    )
                    raw_hole = reg_hole.tolist() if hasattr(reg_hole, "tolist") else reg_hole
                except Exception:
                    pass
            hole_points = [[round(float(x), 2), round(float(y), 2)] for x, y in raw_hole]
            hole_area = _area_m2(hole_points)
            if hole_area < min_hole_area_m2:
                continue
            holes.append(hole_points)
            hole_areas.append(hole_area)
        area_m2 = _area_m2(points)
        height_score = float(np.clip((height_diff - min_height_m) / max(3.0, abs(min_height_m)), 0.0, 1.0))
        area_score = float(np.clip(area_m2 / max(4.0 * min_area_m2, 100.0), 0.0, 1.0))
        confidence = round(min(0.98, 0.55 + 0.30 * height_score + 0.10 * area_score), 3)
        if confidence < min_confidence:
            continue
        features.append({
            "id": "",
            "class": "building",
            "confidence": confidence,
            "geometry": {"type": "polygon", "points": points, "holes": holes},
            "area_m2": round(area_m2, 2),
            "attributes": {
                "height_above_ring_m": round(height_diff, 3),
                "roof_median_z": round(inside_med, 3),
                "ring_median_z": round(ring_med, 3),
                "touches_border": touches_border,
                "mask_area_m2": round(area_px * res * res, 2),
                "hole_count": len(holes),
                "hole_area_m2": round(sum(hole_areas), 2),
                "net_area_m2": round(max(0.0, area_m2 - sum(hole_areas)), 2),
                "regularization": reg_stats,
            },
            "source": "building.roof_color_height_regularized",
        })

    features.sort(key=lambda f: (-f["confidence"], -f["area_m2"]))
    features = features[:limit]
    for idx, feature in enumerate(features, 1):
        feature["id"] = f"B{idx:04d}"

    if features and (plane_enabled or wall_enabled):
        all_points = [p for f in features for p in f["geometry"]["points"]]
        xs = [float(p[0]) for p in all_points]
        ys = [float(p[1]) for p in all_points]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        plane_done = False
        if plane_enabled:
            try:
                from .wallplane import load_vertical_wall_triangles, refine_building_features_wallplane
                triangles = load_vertical_wall_triangles(
                    store.manifest, bbox,
                    verticality=float(plane_cfg.get("verticality", 0.35)),
                    max_faces=int(plane_cfg.get("max_faces", 5_000_000)),
                )
                if len(triangles["centers"]):
                    features = refine_building_features_wallplane(
                        features, triangles,
                        boundary_m=float(plane_cfg.get("boundary_m", 3.0)),
                        search_m=float(plane_cfg.get("search_m", 3.5)),
                        angle_search_deg=float(plane_cfg.get("angle_search_deg", 25.0)),
                        angle_tol_deg=float(plane_cfg.get("angle_tol_deg", 8.0)),
                        offset_tol_m=float(plane_cfg.get("offset_tol_m", 0.35)),
                        perp_tol_deg=float(plane_cfg.get("perp_tol_deg", 5.0)),
                        min_area_m2=float(plane_cfg.get("min_area_m2", 10.0)),
                        min_height_m=float(plane_cfg.get("min_height_m", 1.5)),
                        max_area_change=float(plane_cfg.get("max_area_change", 0.5)),
                    )
                    plane_done = True
            except Exception as e:  # noqa: BLE001
                for f in features:
                    attrs = dict(f.get("attributes") or {})
                    attrs["wall_plane"] = {
                        "status": "error", "error": f"{type(e).__name__}: {e}"}
                    f["attributes"] = attrs
        if wall_enabled and not plane_done:
            try:
                from .wallfit import load_vertical_wall_points, refine_building_features
                wall_points = load_vertical_wall_points(
                    store.manifest, bbox,
                    verticality=float(wall_cfg.get("verticality", 0.35)),
                    max_faces=int(wall_cfg.get("max_faces", 5_000_000)),
                )
                if len(wall_points):
                    features = refine_building_features(
                        features, wall_points,
                        search_m=float(wall_cfg.get("search_m", 1.2)),
                        min_edge_m=float(wall_cfg.get("min_edge_m", 2.0)),
                        min_points=int(wall_cfg.get("min_points", 5)),
                        peak_bin_m=float(wall_cfg.get("peak_bin_m", 0.1)),
                        max_shift_m=float(wall_cfg.get("max_shift_m", 2.0)),
                        band_frac=float(wall_cfg.get("band_frac", 0.1)),
                        max_area_change=float(wall_cfg.get("max_area_change", 0.25)),
                        z_margin_m=float(wall_cfg.get("z_margin_m", 2.0)),
                    )
            except Exception as e:  # noqa: BLE001
                for f in features:
                    attrs = dict(f.get("attributes") or {})
                    attrs["wall_refinement"] = {
                        "status": "error", "error": f"{type(e).__name__}: {e}"}
                    f["attributes"] = attrs
    return features
