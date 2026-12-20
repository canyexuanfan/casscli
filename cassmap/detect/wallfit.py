# -*- coding: utf-8 -*-
"""Refine building footprint positions with vertical wall-face evidence from the mesh.

The roof defenderization already gives straight, orthogonal edges.  This module
uses actual vertical facade triangles from the Source model, finds the dominant
wall plane near each long edge, and shifts that edge to the wall position while
keeping the orthogonalized direction.  It is a refinement, not a new footprint
detector.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from ..dom import _parse_obj, _parse_metadata, _tile_rc
from .regularize import _is_simple, _shoelace


class WallFitError(ValueError):
    """Raised when wall points cannot be loaded from a model source."""


def _source_paths(manifest: dict):
    source = manifest.get("source") or {}
    production = source.get("production_root")
    data_dir = source.get("data_dir")
    if not production or not data_dir:
        return None, None, None
    p, d = Path(production), Path(data_dir)
    if not p.exists() or not d.exists():
        return None, None, None
    origin = source.get("origin")
    if not isinstance(origin, (list, tuple)) or len(origin) < 3:
        try:
            origin, _ = _parse_metadata(p)
        except Exception:  # noqa: BLE001
            return None, None, None
    return p, d, [float(v) for v in origin[:3]]


def load_vertical_wall_points(manifest: dict, bbox, *,
                              verticality: float = 0.35,
                              max_faces: int = 5_000_000) -> np.ndarray:
    """Return world-coordinate centroids (x, y, z) of near-vertical mesh faces.

    ``bbox`` is an absolute xmin,ymin,xmax,ymax box.  If the DOM manifest has
    ``tile_names`` only those tiles are visited; older manifests fall back to all
    tile directories.
    """
    production, data_dir, origin = _source_paths(manifest)
    if production is None or data_dir is None or origin is None:
        return np.empty((0, 3), dtype=np.float64)
    xmin, ymin, xmax, ymax = (float(v) for v in bbox)
    lxmin, lymin, lxmax, lymax = (xmin - origin[0], ymin - origin[1],
                                   xmax - origin[0], ymax - origin[1])
    source = manifest.get("source") or {}
    tile_names = source.get("tile_names")
    tiles: list[Path] = []
    if isinstance(tile_names, list) and tile_names:
        for name in tile_names:
            t = data_dir / str(name)
            if t.is_dir():
                tiles.append(t)
    else:
        for d in sorted(data_dir.iterdir()):
            if d.is_dir() and _tile_rc(d.name):
                tiles.append(d)
    points: list[tuple[float, float, float]] = []
    face_count = 0
    for tile in tiles:
        for obj in sorted(tile.glob("*.obj")):
            verts, _vts, faces, _mats = _parse_obj(obj)
            if not verts or not faces:
                continue
            vv = np.asarray(verts, dtype=np.float64)
            for _mat, a, b, c in faces:
                pa, pb, pc = vv[a[0]], vv[b[0]], vv[c[0]]
                cx = (pa[0] + pb[0] + pc[0]) / 3.0
                cy = (pa[1] + pb[1] + pc[1]) / 3.0
                if not (lxmin <= cx <= lxmax and lymin <= cy <= lymax):
                    continue
                face_count += 1
                if face_count > max_faces:
                    raise WallFitError(f"wall face cap exceeded: > {max_faces}")
                ux, uy, uz = pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2]
                vx, vy, vz = pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2]
                nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
                ln = math.sqrt(nx * nx + ny * ny + nz * nz)
                if ln <= 1e-12 or abs(nz) / ln > verticality:
                    continue
                points.append((cx + origin[0], cy + origin[1],
                               (pa[2] + pb[2] + pc[2]) / 3.0 + origin[2]))
    if not points:
        return np.empty((0, 3), dtype=np.float64)
    return np.asarray(points, dtype=np.float64)


def _parallel_offset(values: np.ndarray, *, bin_width: float, min_points: int,
                     max_shift: float) -> tuple[float, int] | None:
    """Find the dominant wall-plane offset near the current edge."""
    if values.size < min_points:
        return None
    bins = np.floor(values / max(bin_width, 1e-6)).astype(np.int64)
    uniq, counts = np.unique(bins, return_counts=True)
    best = int(counts.max())
    if best < min_points:
        return None
    candidates = []
    for b, c in zip(uniq, counts):
        center = (int(b) + 0.5) * bin_width
        if abs(center) <= max_shift and int(c) >= max(min_points, int(0.5 * best)):
            candidates.append((int(c), -abs(center), int(b)))
    if not candidates:
        return None
    _count, _near, best_bin = max(candidates)
    inliers = values[bins == best_bin]
    shift = float(np.median(inliers))
    if not math.isfinite(shift) or abs(shift) > max_shift:
        return None
    return shift, int(inliers.size)


def _polygon_from_edge_shifts(pts: np.ndarray, shifts: list[float]) -> tuple[np.ndarray, float]:
    """Intersect the current edge directions with per-edge normal shifts."""
    n = len(pts)
    lines = []
    for k in range(n):
        a, b = pts[k], pts[(k + 1) % n]
        seg = b - a
        length = float(np.linalg.norm(seg))
        if length < 1e-9:
            raise WallFitError("degenerate building edge")
        u = seg / length
        normal = np.array([-u[1], u[0]], dtype=np.float64)
        q = a + normal * float(shifts[k])
        lines.append((u, normal, normal @ q))
    vertices = []
    for k in range(n):
        u1, n1, c1 = lines[k - 1]
        _u2, n2, c2 = lines[k]
        det = n1[0] * n2[1] - n1[1] * n2[0]
        if abs(det) < 1e-7:
            raise WallFitError("parallel adjacent wall lines")
        x = (c1 * n2[1] - c2 * n1[1]) / det
        y = (n1[0] * c2 - n2[0] * c1) / det
        vertices.append((x, y))
    new_pts = np.asarray(vertices, dtype=np.float64)
    return new_pts, abs(_shoelace(new_pts))


def refine_building_features(features: list[dict], wall_points: np.ndarray, *,
                             search_m: float = 1.2, min_edge_m: float = 2.0,
                             min_points: int = 5, peak_bin_m: float = 0.1,
                             max_shift_m: float = 2.0, band_frac: float = 0.1,
                             max_area_change: float = 0.25,
                             z_margin_m: float = 2.0) -> list[dict]:
    """Shift each long building edge to the dominant wall-plane position."""
    if wall_points is None or len(wall_points) == 0:
        return features
    walls = np.asarray(wall_points, dtype=np.float64)
    out: list[dict] = []
    for feature in features:
        if not isinstance(feature, dict) or feature.get("class") != "building":
            out.append(feature)
            continue
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict) or geometry.get("type") != "polygon":
            out.append(feature)
            continue
        try:
            pts = np.asarray(geometry.get("points"), dtype=np.float64)
            if len(pts) > 1 and np.linalg.norm(pts[0] - pts[-1]) < 1e-9:
                pts = pts[:-1]
            if len(pts) < 3:
                raise WallFitError("building polygon has fewer than 3 vertices")
            attrs = dict(feature.get("attributes") or {})
            ring_z, roof_z = attrs.get("ring_median_z"), attrs.get("roof_median_z")
            if ring_z is not None and roof_z is not None:
                zsel = (walls[:, 2] >= float(ring_z) + 0.2) & (
                    walls[:, 2] <= float(roof_z) + z_margin_m)
            else:
                zsel = np.ones(len(walls), dtype=bool)
            x0, y0 = pts.min(axis=0) - (search_m + 0.5)
            x1, y1 = pts.max(axis=0) + (search_m + 0.5)
            sel = zsel & (walls[:, 0] >= x0) & (walls[:, 0] <= x1) & (
                walls[:, 1] >= y0) & (walls[:, 1] <= y1)
            candidates = walls[sel]
            if len(candidates) < min_points:
                attrs["wall_refinement"] = {"status": "no_wall_points"}
                feature = dict(feature); feature["attributes"] = attrs
                out.append(feature)
                continue

            original_area = abs(_shoelace(pts))
            shifts: list[float] = [0.0] * len(pts)
            supports: list[int] = [0] * len(pts)
            for k in range(len(pts)):
                a, b = pts[k], pts[(k + 1) % len(pts)]
                seg = b - a
                length = float(np.linalg.norm(seg))
                if length < 1e-9:
                    raise WallFitError("degenerate building edge")
                u = seg / length
                n = np.array([-u[1], u[0]], dtype=np.float64)
                shift = 0.0
                support = 0
                if length >= min_edge_m:
                    rel = candidates[:, :2] - a
                    t = rel @ u
                    off = rel @ n
                    m = (t >= band_frac * length) & (t <= (1.0 - band_frac) * length) & (
                        np.abs(off) <= search_m)
                    if int(m.sum()) >= min_points:
                        found = _parallel_offset(off[m], bin_width=peak_bin_m,
                                                 min_points=min_points,
                                                 max_shift=max_shift_m)
                        if found is not None:
                            shift, support = found
                shifts[k] = shift
                supports[k] = support

            active = {k for k, support in enumerate(supports) if support > 0}
            if not active:
                attrs["wall_refinement"] = {
                    "status": "no_wall_support",
                    "candidate_wall_points": int(len(candidates)),
                    "edges_refined": 0,
                    "edges_total": len(pts),
                }
                feature = dict(feature); feature["attributes"] = attrs
                out.append(feature)
                continue

            # Full-fit geometry can cross a short adjacent edge.  Drop the
            # weakest-supported shifted edge(s), keeping all remaining edge
            # directions (and therefore the building's orthogonalization), until
            # the polygon is simple and within the area budget.
            dropped: list[int] = []
            new_pts = None
            new_area = None
            chosen_shifts = None
            last_reason = "invalid_geometry"
            while active:
                trial = [shifts[k] if k in active else 0.0 for k in range(len(pts))]
                try:
                    cand_pts, cand_area = _polygon_from_edge_shifts(pts, trial)
                    if (not np.all(np.isfinite(cand_pts)) or cand_area < 1.0
                            or abs(cand_area - original_area) / max(original_area, 1.0) > max_area_change
                            or not _is_simple(cand_pts)):
                        raise WallFitError("rejected geometry")
                    new_pts, new_area, chosen_shifts = cand_pts, cand_area, trial
                    break
                except WallFitError as e:
                    last_reason = str(e)
                    drop = min(active, key=lambda k: (supports[k], abs(shifts[k]), k))
                    active.remove(drop)
                    dropped.append(drop)

            if chosen_shifts is None:
                attrs["wall_refinement"] = {
                    "status": "rejected_geometry",
                    "candidate_wall_points": int(len(candidates)),
                    "edges_refined": 0,
                    "edges_total": len(pts),
                    "dropped_edges": sorted(dropped),
                    "reason": last_reason,
                }
                feature = dict(feature); feature["attributes"] = attrs
                out.append(feature)
                continue

            refined_edges = len(active)
            feature = dict(feature)
            feature["geometry"] = {"type": "polygon", "points": [
                [round(float(x), 2), round(float(y), 2)] for x, y in new_pts]}
            feature["area_m2"] = round(float(new_area), 2)
            attrs["wall_refinement"] = {
                "status": "ok",
                "candidate_wall_points": int(len(candidates)),
                "edges_refined": refined_edges,
                "edges_total": len(pts),
                "dropped_edges": sorted(dropped),
                "fallback_used": bool(dropped),
                "median_abs_shift_m": round(float(np.median([abs(chosen_shifts[k]) for k in active])), 3),
                "max_abs_shift_m": round(float(max(abs(chosen_shifts[k]) for k in active)), 3),
                "edge_support": supports,
            }
            feature["attributes"] = attrs
            out.append(feature)
        except Exception as e:  # noqa: BLE001
            attrs = dict(feature.get("attributes") or {})
            attrs["wall_refinement"] = {"status": "error", "error": f"{type(e).__name__}: {e}"}
            feature = dict(feature); feature["attributes"] = attrs
            out.append(feature)
    return out
