# -*- coding: utf-8 -*-
"""Wall-plane-first building evidence from the source mesh.

Base coordinates are derived from wall faces, not roof outline offsets.  A
wall face cluster is fitted to a vertical plane; the plane's horizontal trace is
a wall line.  Building footprints will be assembled from these wall lines after
wall clustering and adjacency checks.
"""
from __future__ import annotations

import math
from pathlib import Path

import cv2
import numpy as np

from ..dom import _parse_obj, _tile_rc
from .regularize import _is_simple, _shoelace
from .wallfit import WallFitError, _source_paths


def load_vertical_wall_triangles(manifest: dict, bbox, *,
                                 verticality: float = 0.35,
                                 max_faces: int = 5_000_000) -> dict:
    """Load near-vertical mesh triangles in an absolute world-coordinate bbox."""
    production, data_dir, origin = _source_paths(manifest)
    if production is None or data_dir is None or origin is None:
        return {"centers": np.empty((0, 3)), "normals": np.empty((0, 3)),
                "areas": np.empty((0,)), "vertices": np.empty((0, 3, 3))}
    xmin, ymin, xmax, ymax = (float(v) for v in bbox)
    lxmin, lymin, lxmax, lymax = (xmin - origin[0], ymin - origin[1],
                                   xmax - origin[0], ymax - origin[1])
    source = manifest.get("source") or {}
    tile_names = source.get("tile_names")
    tiles: list[Path] = []
    if isinstance(tile_names, list) and tile_names:
        for name in tile_names:
            p = data_dir / str(name)
            if p.is_dir():
                tiles.append(p)
    else:
        for p in sorted(data_dir.iterdir()):
            if p.is_dir() and _tile_rc(p.name):
                tiles.append(p)
    centers: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    areas: list[float] = []
    vertices: list[list[list[float]]] = []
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
                centers.append((cx + origin[0], cy + origin[1],
                                (pa[2] + pb[2] + pc[2]) / 3.0 + origin[2]))
                normals.append((nx / ln, ny / ln, nz / ln))
                areas.append(0.5 * ln)
                vertices.append([
                    [pa[0] + origin[0], pa[1] + origin[1], pa[2] + origin[2]],
                    [pb[0] + origin[0], pb[1] + origin[1], pb[2] + origin[2]],
                    [pc[0] + origin[0], pc[1] + origin[1], pc[2] + origin[2]],
                ])
    if not centers:
        return {"centers": np.empty((0, 3)), "normals": np.empty((0, 3)),
                "areas": np.empty((0,)), "vertices": np.empty((0, 3, 3))}
    return {
        "centers": np.asarray(centers, dtype=np.float64),
        "normals": np.asarray(normals, dtype=np.float64),
        "areas": np.asarray(areas, dtype=np.float64),
        "vertices": np.asarray(vertices, dtype=np.float64),
    }


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    order = np.argsort(values, kind="mergesort")
    vals = np.asarray(values, dtype=np.float64)[order]
    w = np.asarray(weights, dtype=np.float64)[order]
    total = float(w.sum())
    if total <= 0:
        return float(np.median(vals))
    c = np.cumsum(w)
    pos = int(np.searchsorted(c, total * 0.5, side="left"))
    pos = min(pos, len(vals) - 1)
    return float(vals[pos])


def _canonical_normals(normals: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    n2 = np.asarray(normals[:, :2], dtype=np.float64)
    ln = np.linalg.norm(n2, axis=1)
    good = ln > 1e-9
    n2 = n2 / np.maximum(ln, 1e-12)[:, None]
    flip = (n2[:, 1] < 0) | ((np.abs(n2[:, 1]) <= 1e-12) & (n2[:, 0] < 0))
    n2[flip] *= -1.0
    theta = np.mod(np.arctan2(n2[:, 1], n2[:, 0]), np.pi)
    return n2, theta


def _angle_diff(a: np.ndarray, b: float) -> np.ndarray:
    d = np.abs(np.asarray(a) - float(b))
    return np.minimum(d, np.pi - d)


def _line_from_edge(a, b, origin_xy) -> dict:
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    edge = b - a
    length = float(np.linalg.norm(edge))
    if length <= 1e-9:
        raise WallFitError("degenerate building edge")
    u = edge / length
    normal = np.array([-u[1], u[0]], dtype=np.float64)
    if normal[1] < 0 or (abs(normal[1]) <= 1e-12 and normal[0] < 0):
        normal = -normal
    theta = float(np.mod(math.atan2(normal[1], normal[0]), math.pi))
    origin = np.asarray(origin_xy, dtype=np.float64)
    c_ref = float((a - origin) @ normal)
    return {
        "normal": [float(normal[0]), float(normal[1])],
        "theta_deg": round(math.degrees(theta), 4),
        "offset": c_ref,
        "origin_xy": [float(origin[0]), float(origin[1])],
        "length_m": round(length, 3),
        "area_m2": 0.0,
        "height_m": 0.0,
        "triangles": 0,
        "member_centers": np.array([a - origin, b - origin], dtype=np.float64),
        "member_areas": np.ones(2, dtype=np.float64),
        "fallback": True,
    }


def _point_segment_distance(points: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    ab = np.asarray(b, dtype=np.float64) - np.asarray(a, dtype=np.float64)
    length = float(np.linalg.norm(ab))
    if length <= 1e-9:
        return np.linalg.norm(points - a[None, :], axis=1)
    u = ab / length
    rel = points - a[None, :]
    t = np.clip(rel @ u, 0.0, length)
    closest = a[None, :] + t[:, None] * u[None, :]
    return np.linalg.norm(points - closest, axis=1)


def fit_wall_line_near_edge(triangles: dict, a, b, origin_xy, *,
                            search_m: float = 3.5,
                            angle_search_deg: float = 25.0,
                            angle_tol_deg: float = 8.0,
                            offset_tol_m: float = 0.35,
                            min_area_m2: float = 10.0,
                            min_height_m: float = 1.5) -> dict | None:
    """Fit one vertical wall line from triangles near a coarse building edge.

    The coarse edge is only a search seed; the wall direction and offset are
    estimated from the triangle normals and plane offsets, not from the edge.
    """
    centers = np.asarray(triangles.get("centers"), dtype=np.float64)
    normals = np.asarray(triangles.get("normals"), dtype=np.float64)
    areas = np.asarray(triangles.get("areas"), dtype=np.float64)
    vertices = np.asarray(triangles.get("vertices"), dtype=np.float64)
    if centers.size == 0:
        return None
    mesh_xy = centers[:, :2]
    dist = _point_segment_distance(mesh_xy, np.asarray(a, dtype=np.float64),
                                   np.asarray(b, dtype=np.float64))
    n2, theta = _canonical_normals(normals)
    edge = np.asarray(b, dtype=np.float64) - np.asarray(a, dtype=np.float64)
    edge_len = float(np.linalg.norm(edge))
    if edge_len <= 1e-9:
        return None
    eu = edge / edge_len
    edge_normal = np.array([-eu[1], eu[0]], dtype=np.float64)
    edge_theta = float(np.mod(math.atan2(edge_normal[1], edge_normal[0]), math.pi))
    candidate = (dist <= search_m) & (_angle_diff(theta, edge_theta) <= math.radians(angle_search_deg))
    idx = np.flatnonzero(candidate)
    if idx.size < 5 or float(areas[idx].sum()) < 2.0:
        return None
    local = centers[idx, :2] - np.asarray(origin_xy, dtype=np.float64)[None, :]
    theta_i = theta[idx]
    areas_i = areas[idx]
    n_i = n2[idx]
    nbins = 90
    bin_width = math.pi / nbins
    hist = np.bincount(
        np.clip((theta_i / bin_width).astype(np.int64), 0, nbins - 1),
        weights=areas_i, minlength=nbins,
    )
    peak = int(hist.argmax())
    angle_center = (peak + 0.5) * bin_width
    sel = _angle_diff(theta_i, angle_center) <= math.radians(angle_tol_deg)
    if int(sel.sum()) < 5:
        return None
    nfix = np.array([math.cos(angle_center), math.sin(angle_center)], dtype=np.float64)
    cvals = local @ nfix
    cv_sel = cvals[sel]
    cb = np.floor(cv_sel / 0.15).astype(np.int64)
    uniq, inv = np.unique(cb, return_inverse=True)
    support = np.bincount(inv, weights=areas_i[sel])
    peak_c = (float(uniq[int(support.argmax())]) + 0.5) * 0.15
    mem = sel & (np.abs(cvals - peak_c) <= offset_tol_m)
    if mem.sum() < 5 or float(areas_i[mem].sum()) < min_area_m2:
        return None
    navg = (n_i[mem] * areas_i[mem, None]).sum(axis=0)
    nlen = float(np.linalg.norm(navg))
    if nlen <= 1e-9:
        return None
    navg = navg / nlen
    c_ref = _weighted_median(local[mem] @ navg, areas_i[mem])
    mem_vertices = vertices[idx[mem]].reshape(-1, 3)
    tangent = np.array([-navg[1], navg[0]], dtype=np.float64)
    s = mem_vertices[:, :2] @ tangent
    length = float(np.percentile(s, 99.0) - np.percentile(s, 1.0))
    area = float(areas_i[mem].sum())
    height = area / max(length, 1e-6)
    if height < min_height_m:
        return None
    theta_ref = float(np.mod(math.atan2(navg[1], navg[0]), math.pi))
    return {
        "normal": [float(navg[0]), float(navg[1])],
        "theta_deg": round(math.degrees(theta_ref), 4),
        "offset": float(c_ref),
        "origin_xy": [float(origin_xy[0]), float(origin_xy[1])],
        "length_m": round(length, 3),
        "area_m2": round(area, 3),
        "height_m": round(height, 3),
        "triangles": int(mem.sum()),
        "member_centers": (local[mem]).copy(),
        "member_areas": areas_i[mem].copy(),
    }


def snap_and_intersect_wall_lines(lines: list[dict | None], original_points,
                                  *, perp_tol_deg: float = 5.0,
                                  reference_line: dict | None = None) -> dict:
    """Snap near-perpendicular adjacent walls and intersect ordered wall lines.

    The first fitted wall line is the orientation reference.  A later wall is
    snapped to exact perpendicular only when its fitted normal is within
    ``perp_tol_deg`` of perpendicular; its offset is re-fitted from its own
    wall triangles with the snapped normal.  A wall that is not near
    perpendicular keeps its measured direction and position.  For an inner
    courtyard ring, pass the outer ring's first line as ``reference_line`` so
    the inner ring uses the same building orientation.
    """
    if not lines or any(line is None for line in lines):
        return {"ok": False, "error": "one or more wall lines are missing"}
    origin = np.asarray(lines[0]["origin_xy"], dtype=np.float64)
    ref = reference_line or lines[0]
    ref_theta = math.radians(float(ref["theta_deg"]))
    out_lines = []
    for i, line in enumerate(lines):
        normal = np.asarray(line["normal"], dtype=np.float64)
        theta = math.radians(float(line["theta_deg"]))
        snapped = False
        snap_reason = "measured"
        if i > 0 or reference_line is not None:
            diff = abs((theta - ref_theta) % math.pi)
            diff = min(diff, math.pi - diff)
            if abs(math.degrees(diff) - 90.0) <= perp_tol_deg:
                target = (ref_theta + math.pi / 2.0) % math.pi
                n_target = np.array([math.cos(target), math.sin(target)], dtype=np.float64)
                if float(n_target @ normal) < 0:
                    n_target = -n_target
                mc = np.asarray(line["member_centers"], dtype=np.float64)
                ma = np.asarray(line["member_areas"], dtype=np.float64)
                normal = n_target
                theta = target
                c_ref = _weighted_median(mc @ normal, ma)
                snapped = True
                snap_reason = "perpendicular_to_first_wall"
            else:
                c_ref = float(line["offset"])
        else:
            c_ref = float(line["offset"])
        out_lines.append({
            **line,
            "normal": [float(normal[0]), float(normal[1])],
            "theta_deg": round(math.degrees(theta), 4),
            "offset": float(c_ref),
            "snapped": snapped,
            "snap_reason": snap_reason,
        })
    vertices = []
    for i in range(len(out_lines)):
        l1 = out_lines[i - 1]
        l2 = out_lines[i]
        n1 = np.asarray(l1["normal"], dtype=np.float64)
        n2 = np.asarray(l2["normal"], dtype=np.float64)
        c1 = float(l1["offset"])
        c2 = float(l2["offset"])
        det = n1[0] * n2[1] - n1[1] * n2[0]
        if abs(det) < 1e-7:
            return {"ok": False, "error": f"parallel adjacent wall lines {i - 1}/{i}"}
        x = (c1 * n2[1] - c2 * n1[1]) / det
        y = (n1[0] * c2 - n2[0] * c1) / det
        vertices.append([float(x + origin[0]), float(y + origin[1])])
    return {"ok": True, "points": vertices, "lines": out_lines}


def _select_building_triangles(triangles: dict, rings: list[np.ndarray], *,
                               boundary_m: float, z_lo: float | None,
                               z_hi: float | None) -> dict:
    centers = np.asarray(triangles.get("centers"), dtype=np.float64)
    if centers.size == 0:
        return {k: np.asarray(triangles.get(k)) for k in ("centers", "normals", "areas", "vertices")}
    clean_rings = [np.asarray(r, dtype=np.float64) for r in rings if len(r) >= 3]
    if not clean_rings:
        return {k: np.asarray(triangles.get(k))[0:0] for k in ("centers", "normals", "areas", "vertices")}
    all_points = np.vstack(clean_rings)
    xmin, ymin = all_points.min(axis=0)
    xmax, ymax = all_points.max(axis=0)
    mask = ((centers[:, 0] >= xmin - boundary_m) & (centers[:, 0] <= xmax + boundary_m)
            & (centers[:, 1] >= ymin - boundary_m) & (centers[:, 1] <= ymax + boundary_m))
    if z_lo is not None:
        mask &= centers[:, 2] >= float(z_lo)
    if z_hi is not None:
        mask &= centers[:, 2] <= float(z_hi)
    if boundary_m > 0:
        polys = [r.astype(np.float32).reshape(-1, 1, 2) for r in clean_rings]
        idx = np.flatnonzero(mask)
        keep = []
        for i in idx:
            point = (float(centers[i, 0]), float(centers[i, 1]))
            if any(abs(cv2.pointPolygonTest(poly, point, True)) <= boundary_m for poly in polys):
                keep.append(i)
        mask[:] = False
        mask[np.asarray(keep, dtype=np.int64)] = True
    return {k: np.asarray(triangles.get(k))[mask]
            for k in ("centers", "normals", "areas", "vertices")}


def refine_building_features_wallplane(
        features: list[dict], triangles: dict, *,
        boundary_m: float = 3.0,
        search_m: float = 3.5,
        angle_search_deg: float = 25.0,
        angle_tol_deg: float = 8.0,
        offset_tol_m: float = 0.35,
        perp_tol_deg: float = 5.0,
        min_area_m2: float = 10.0,
        min_height_m: float = 1.5,
        max_area_change: float = 0.5) -> list[dict]:
    """Refit every ring of a building from wall triangles and snap it.

    Roof polygon rings are used only to order and seed the wall search.  Each
    wall line direction and offset comes from its own vertical triangle cluster;
    the first outer wall is the orientation reference and near-perpendicular
    later walls (including courtyard rings) are snapped with their offset
    refitted from their own triangles.
    """
    out: list[dict] = []
    for feature in features:
        if not isinstance(feature, dict) or feature.get("class") != "building":
            out.append(feature)
            continue
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict) or geometry.get("type") != "polygon":
            out.append(feature)
            continue
        attrs = dict(feature.get("attributes") or {})
        try:
            pts = np.asarray(geometry.get("points"), dtype=np.float64)
            if len(pts) > 1 and np.linalg.norm(pts[0] - pts[-1]) < 1e-9:
                pts = pts[:-1]
            if len(pts) < 3:
                raise WallFitError("building polygon has fewer than 3 vertices")
            raw_holes = geometry.get("holes") or []
            if not isinstance(raw_holes, list):
                raw_holes = []
            hole_rings: list[np.ndarray] = []
            for hole in raw_holes:
                try:
                    h = np.asarray(hole, dtype=np.float64)
                except Exception:
                    continue
                if len(h) > 1 and np.linalg.norm(h[0] - h[-1]) < 1e-9:
                    h = h[:-1]
                if len(h) >= 3:
                    hole_rings.append(h)
            rings = [pts] + hole_rings
            ring_z = attrs.get("ring_median_z")
            roof_z = attrs.get("roof_median_z")
            z_lo = float(ring_z) - 0.5 if ring_z is not None else None
            z_hi = float(roof_z) + 2.0 if roof_z is not None else None
            sub = _select_building_triangles(
                triangles, rings, boundary_m=boundary_m, z_lo=z_lo, z_hi=z_hi
            )
            if len(sub["centers"]) < 20:
                raise WallFitError("insufficient wall triangles near building")
            origin = sub["centers"][:, :2].mean(axis=0)
            summary_lines: list[dict] = []
            ring_points: list[list[list[float]]] = []
            fallback_edges: list[int] = []
            fallback_holes: list[dict] = []
            outer_ref_line = None
            for ring_index, ring_pts in enumerate(rings):
                lines: list[dict] = []
                ring_fallbacks: list[int] = []
                for i in range(len(ring_pts)):
                    a, b = ring_pts[i], ring_pts[(i + 1) % len(ring_pts)]
                    line = fit_wall_line_near_edge(
                        sub, a, b, origin,
                        search_m=search_m, angle_search_deg=angle_search_deg,
                        angle_tol_deg=angle_tol_deg, offset_tol_m=offset_tol_m,
                        min_area_m2=min_area_m2, min_height_m=min_height_m,
                    )
                    if line is None:
                        line = _line_from_edge(a, b, origin)
                        ring_fallbacks.append(i)
                    lines.append(line)
                result = snap_and_intersect_wall_lines(
                    lines, ring_pts, perp_tol_deg=perp_tol_deg,
                    reference_line=(outer_ref_line if ring_index > 0 else None),
                )
                if not result.get("ok"):
                    if ring_index == 0:
                        raise WallFitError("outer wall ring: " + str(result.get("error")))
                    fallback_holes.append({"ring": ring_index - 1,
                                           "edges": ring_fallbacks,
                                           "error": result.get("error")})
                    ring_points.append([[round(float(x), 2), round(float(y), 2)]
                                        for x, y in ring_pts])
                    continue
                new_ring = np.asarray(result["points"], dtype=np.float64)
                if (not np.all(np.isfinite(new_ring)) or abs(_shoelace(new_ring)) < 1.0
                        or not _is_simple(new_ring)):
                    if ring_index == 0:
                        raise WallFitError("outer wall ring rejected geometry")
                    fallback_holes.append({"ring": ring_index - 1,
                                           "edges": ring_fallbacks,
                                           "error": "rejected_geometry"})
                    ring_points.append([[round(float(x), 2), round(float(y), 2)]
                                        for x, y in ring_pts])
                    continue
                if ring_index == 0:
                    outer_ref_line = result["lines"][0]
                    fallback_edges = ring_fallbacks
                elif ring_fallbacks:
                    fallback_holes.append({"ring": ring_index - 1,
                                           "edges": ring_fallbacks})
                ring_points.append([[round(float(x), 2), round(float(y), 2)]
                                    for x, y in new_ring])
                for idx, line in enumerate(result["lines"]):
                    summary_lines.append({
                        "ring": "outer" if ring_index == 0 else f"hole{ring_index - 1}",
                        "edge_index": idx,
                        "theta_deg": line.get("theta_deg"),
                        "offset": round(float(line.get("offset", 0.0)), 4),
                        "normal": line.get("normal"),
                        "area_m2": line.get("area_m2"),
                        "length_m": line.get("length_m"),
                        "height_m": line.get("height_m"),
                        "triangles": line.get("triangles"),
                        "snapped": bool(line.get("snapped")),
                        "snap_reason": line.get("snap_reason"),
                        "fallback": bool(line.get("fallback")),
                    })
            new_pts = np.asarray(ring_points[0], dtype=np.float64)
            new_holes = [np.asarray(h, dtype=np.float64) for h in ring_points[1:]]
            original_area = abs(_shoelace(pts))
            new_area = abs(_shoelace(new_pts))
            if (not np.all(np.isfinite(new_pts)) or new_area < 1.0
                    or abs(new_area - original_area) / max(original_area, 1.0) > max_area_change
                    or not _is_simple(new_pts)):
                raise WallFitError("outer wall ring failed area/simplicity validation")
            hole_area_new = sum(abs(_shoelace(h)) for h in new_holes)
            attrs["wall_plane"] = {
                "status": "ok_with_fallback" if (fallback_edges or fallback_holes) else "ok",
                "fallback_edges": fallback_edges,
                "fallback_holes": fallback_holes,
                "first_wall_theta_deg": outer_ref_line.get("theta_deg") if outer_ref_line else None,
                "area_original_m2": round(float(original_area), 2),
                "area_new_m2": round(float(new_area), 2),
                "hole_count": len(new_holes),
                "hole_area_m2": round(float(hole_area_new), 2),
                "net_area_m2": round(float(max(0.0, new_area - hole_area_new)), 2),
                "lines": summary_lines,
            }
            feature = dict(feature)
            feature["geometry"] = {
                "type": "polygon",
                "points": [[round(float(x), 2), round(float(y), 2)] for x, y in new_pts],
                "holes": [[[round(float(x), 2), round(float(y), 2)] for x, y in h]
                          for h in new_holes],
            }
            feature["area_m2"] = round(float(new_area), 2)
            feature["attributes"] = attrs
            out.append(feature)
        except Exception as e:  # noqa: BLE001
            attrs["wall_plane"] = {"status": "error", "error": f"{type(e).__name__}: {e}"}
            feature = dict(feature); feature["attributes"] = attrs
            out.append(feature)
    return out


def cluster_wall_planes(triangles: dict, *,
                        angle_bin_deg: float = 2.0,
                        angle_tol_deg: float = 8.0,
                        c_bin_m: float = 0.15,
                        offset_tol_m: float = 0.35,
                        min_area_m2: float = 2.0,
                        min_triangles: int = 5) -> list[dict]:
    """Cluster wall triangles into vertical plane lines and fit each line."""
    centers = np.asarray(triangles.get("centers"), dtype=np.float64)
    normals = np.asarray(triangles.get("normals"), dtype=np.float64)
    areas = np.asarray(triangles.get("areas"), dtype=np.float64)
    vertices = np.asarray(triangles.get("vertices"), dtype=np.float64)
    if centers.size == 0:
        return []
    n2, theta = _canonical_normals(normals)
    # Work in a building-local XY frame so sub-degree normal jitter does not
    # translate into huge plane-offset errors at projected coordinates ~1e6.
    origin_xy = np.array([centers[:, 0].mean(), centers[:, 1].mean()], dtype=np.float64)
    local_xy = centers[:, :2] - origin_xy[None, :]
    active = np.ones(len(centers), dtype=bool)
    nbins = max(1, int(round(math.pi / math.radians(angle_bin_deg))))
    bin_width = math.pi / nbins
    clusters: list[dict] = []
    while bool(active.any()):
        idx = np.flatnonzero(active)
        if idx.size == 0:
            break
        hist = np.bincount(
            np.clip((theta[idx] / bin_width).astype(np.int64), 0, nbins - 1),
            weights=areas[idx], minlength=nbins,
        )
        if float(hist.max()) < min_area_m2:
            break
        peak_bin = int(hist.argmax())
        angle_center = (peak_bin + 0.5) * bin_width
        selected = idx[_angle_diff(theta[idx], angle_center) <= math.radians(angle_tol_deg)]
        if selected.size < min_triangles:
            break
        # Use one fixed direction for the offset histogram.  Per-triangle
        # normals have a few degrees of mesh jitter; using each triangle's own
        # offset would smear the very plane we are trying to find.
        nfix = np.array([math.cos(angle_center), math.sin(angle_center)])
        cvals = local_xy[selected] @ nfix
        w = areas[selected]
        cb = np.floor(cvals / max(c_bin_m, 1e-6)).astype(np.int64)
        uniq, inv = np.unique(cb, return_inverse=True)
        support = np.bincount(inv, weights=w)
        peak_c = (float(uniq[int(support.argmax())]) + 0.5) * c_bin_m
        members = selected[np.abs(cvals - peak_c) <= offset_tol_m]
        if (members.size < min_triangles
                or float(areas[members].sum()) < min_area_m2):
            break
        navg = (n2[members] * areas[members, None]).sum(axis=0)
        nlen = float(np.linalg.norm(navg))
        if nlen <= 1e-9:
            break
        navg = navg / nlen
        theta_ref = float(np.mod(math.atan2(navg[1], navg[0]), math.pi))
        c_members = local_xy[members] @ navg
        c_ref = _weighted_median(c_members, areas[members])
        c_sel = local_xy @ navg
        members2 = np.flatnonzero(
            active
            & (_angle_diff(theta, theta_ref) <= math.radians(angle_tol_deg))
            & (np.abs(c_sel - c_ref) <= offset_tol_m)
        )
        if members2.size < min_triangles or float(areas[members2].sum()) < min_area_m2:
            members2 = members
        active[members2] = False
        members2 = np.unique(members2)
        points = centers[members2, :2]
        verts = vertices[members2].reshape(-1, 3)
        tangent = np.array([-navg[1], navg[0]], dtype=np.float64)
        s = (verts[:, :2] * tangent[None, :]).sum(axis=1)
        c_members = local_xy[members2] @ navg
        residual = float(np.median(np.abs(c_members - c_ref)))
        clusters.append({
            "normal": [float(navg[0]), float(navg[1])],
            "origin_xy": [float(origin_xy[0]), float(origin_xy[1])],
            "theta_deg": round(math.degrees(theta_ref), 4),
            "offset": float(c_ref),
            "tangent": [float(tangent[0]), float(tangent[1])],
            "s_min": float(np.percentile(s, 1.0)),
            "s_max": float(np.percentile(s, 99.0)),
            "area_m2": round(float(areas[members2].sum()), 3),
            "triangles": int(members2.size),
            "residual_m": round(residual, 4),
            "centroid": [float(points[:, 0].mean()), float(points[:, 1].mean())],
            "member_indices": members2.tolist(),
        })
    return clusters
