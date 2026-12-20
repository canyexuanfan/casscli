# -*- coding: utf-8 -*-
"""Regularize a noisy building boundary into straight, locally orthogonal walls.

The input is an ordered polygon derived from a roof/building mask.  The output
is produced by:
  1. large-tolerance simplification (suppresses small roof/mesh bumps),
  2. line fitting against the original boundary points for each coarse edge,
  3. snapping near-axis edges to a dominant orthogonal frame,
  4. merging consecutive edges snapped to the same axis,
  5. intersecting/extending neighboring wall lines to recover corners.

If the line arrangement is topologically invalid, the original polygon is
returned unchanged and the stats record the reason (caller must keep it visible).
"""
from __future__ import annotations

import math

import cv2
import numpy as np


def _shoelace(points: np.ndarray) -> float:
    q = points - points.mean(axis=0)
    return 0.5 * float(np.sum(q[:, 0] * np.roll(q[:, 1], -1) - q[:, 1] * np.roll(q[:, 0], -1)))


def _segments_intersect(a, b, c, d) -> bool:
    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
    return (o1 * o2 < 0) and (o3 * o4 < 0)


def _is_simple(points: np.ndarray) -> bool:
    n = len(points)
    for i in range(n):
        a, b = points[i], points[(i + 1) % n]
        for j in range(i + 2, n):
            if (j + 1) % n == i:
                continue
            c, d = points[j], points[(j + 1) % n]
            if _segments_intersect(a, b, c, d):
                return False
    return True


def _pca_angle(points: np.ndarray) -> float:
    q = points - points.mean(axis=0)
    cov = q.T @ q
    vals, vecs = np.linalg.eigh(cov)
    v = vecs[:, int(np.argmax(vals))]
    return math.atan2(float(v[1]), float(v[0]))


def _fit_line(points: np.ndarray, angle: float):
    normal = np.array([-math.sin(angle), math.cos(angle)], dtype=np.float64)
    return normal, float(np.median(points @ normal))


def _intersect(n1, c1, n2, c2):
    det = n1[0] * n2[1] - n1[1] * n2[0]
    if abs(det) < 1e-7:
        return None
    return np.array([(c1 * n2[1] - c2 * n1[1]) / det,
                     (n1[0] * c2 - n2[0] * c1) / det], dtype=np.float64)


def _wrap_diff(a: float, b: float) -> float:
    return abs((a - b + math.pi / 2) % math.pi - math.pi / 2)


def _same_axis(a: float, b: float) -> bool:
    return abs(((a - b) + math.pi / 2) % math.pi - math.pi / 2) < 1e-6


def _nearest_indices(orig: np.ndarray, coarse: np.ndarray):
    d = ((orig[None, :, :] - coarse[:, None, :]) ** 2).sum(axis=2)
    return d.argmin(axis=1), d.min(axis=1)


def regularize_building_polygon(points, *, coarse_eps_m: float = 5.0,
                                ortho_tol_deg: float = 20.0,
                                min_orientation_segment_m: float = 2.0,
                                use_orthogonal: bool = True):
    """Return (regularized points Nx2, stats dict).  On failure return input points."""
    pts = np.asarray(points, dtype=np.float64)
    if len(pts) > 1 and np.linalg.norm(pts[0] - pts[-1]) < 1e-9:
        pts = pts[:-1]
    if len(pts) < 3:
        return pts, {"status": "too_few_points", "original_vertices": len(pts)}
    origin = pts.mean(axis=0)
    local = pts - origin
    coarse = cv2.approxPolyDP(local.astype(np.float32).reshape(-1, 1, 2),
                              float(coarse_eps_m), True).reshape(-1, 2).astype(np.float64)
    if len(coarse) < 3:
        return pts, {"status": "coarse_too_few", "original_vertices": len(pts),
                     "coarse_vertices": len(coarse)}
    idx, _match_d = _nearest_indices(local, coarse)
    keep: list[int] = []
    for i in idx:
        i = int(i)
        if not keep or i > keep[-1]:
            keep.append(i)
    if len(keep) < 3:
        return pts, {"status": "index_failed", "original_vertices": len(pts),
                     "coarse_vertices": len(coarse)}
    n = len(pts)
    raw_segments: list[dict] = []
    for k in range(len(keep)):
        ia, ib = keep[k], keep[(k + 1) % len(keep)]
        if ib <= ia:
            ib += n
        seg_pts = np.array([local[j % n] for j in range(ia, ib + 1)], dtype=np.float64)
        length = float(np.linalg.norm(seg_pts[-1] - seg_pts[0]))
        raw_segments.append({"pts": seg_pts, "length": length,
                             "pca": _pca_angle(seg_pts)})
    weighted = [(s["pca"], s["length"]) for s in raw_segments
                if s["length"] >= min_orientation_segment_m]
    if weighted:
        s = sum(w * math.sin(4 * a) for a, w in weighted)
        c = sum(w * math.cos(4 * a) for a, w in weighted)
        theta = 0.25 * math.atan2(s, c)
    else:
        theta = 0.0
    tol = math.radians(ortho_tol_deg)
    for seg in raw_segments:
        best_axis, best_diff = None, 1e9
        for q in range(4):
            axis = theta + q * math.pi / 2
            diff = _wrap_diff(seg["pca"], axis)
            if diff < best_diff:
                best_diff, best_axis = diff, axis
        seg["snap"] = bool(use_orthogonal and best_diff <= tol)
        seg["axis"] = best_axis

    # Consecutive segments snapped to the same axis are one wall plus noise.
    segments = raw_segments
    while len(segments) > 3:
        found = False
        for i in range(len(segments)):
            j = (i + 1) % len(segments)
            a, b = segments[i], segments[j]
            if not (a["snap"] and b["snap"] and _same_axis(a["axis"], b["axis"])):
                continue
            merged_pts = np.vstack([a["pts"], b["pts"][1:]])
            merged = {"pts": merged_pts,
                      "length": float(np.linalg.norm(merged_pts[-1] - merged_pts[0])),
                      "pca": a["axis"], "snap": True, "axis": a["axis"]}
            if j == 0:
                segments[i] = merged
                segments.pop(0)
            else:
                segments[i] = merged
                segments.pop(j)
            found = True
            break
        if not found:
            break

    lines = []
    snap_flags = []
    for seg in segments:
        if seg["length"] < 1e-8:
            return pts, {"status": "zero_segment", "original_vertices": len(pts),
                         "coarse_vertices": len(keep), "theta_deg": math.degrees(theta)}
        angle = seg["axis"] if seg["snap"] else seg["pca"]
        lines.append(_fit_line(seg["pts"], angle))
        snap_flags.append(seg["snap"])

    vertices = []
    for k in range(len(lines)):
        n1, c1 = lines[k - 1]
        n2, c2 = lines[k]
        v = _intersect(n1, c1, n2, c2)
        if v is None:
            return pts, {"status": "parallel_neighbors", "original_vertices": len(pts),
                         "coarse_vertices": len(keep), "theta_deg": math.degrees(theta)}
        vertices.append(v + origin)
    out = np.asarray(vertices, dtype=np.float64)
    if (not np.all(np.isfinite(out)) or not _is_simple(out)
            or abs(_shoelace(out)) < 1.0):
        return pts, {"status": "invalid_polygon", "original_vertices": len(pts),
                     "coarse_vertices": len(keep), "theta_deg": math.degrees(theta)}
    return out, {
        "status": "ok",
        "original_vertices": len(pts),
        "coarse_vertices": len(keep),
        "segments_before_merge": len(raw_segments),
        "final_vertices": len(out),
        "theta_deg": round(math.degrees(theta), 3),
        "snapped_edges": int(sum(snap_flags)),
        "edge_count": len(lines),
        "area_original_m2": round(abs(_shoelace(pts)), 3),
        "area_final_m2": round(abs(_shoelace(out)), 3),
        "coarse_eps_m": coarse_eps_m,
        "ortho_tol_deg": ortho_tol_deg,
    }
