# -*- coding: utf-8 -*-
"""Road centerline network candidates from a DOM + DSM pair.

Asphalt-coloured pixels are segmented and thinned with Zhang-Suen.  The
skeleton is converted to a pixel graph and every branch is emitted as a
polyline; pure cycles become closed-loop polylines.  This covers internal
loops, T-junctions and multi-way junctions without requiring a connection to
the raster border.  Width comes from the distance transform of the road mask.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from .common import RasterStore


def _odd(value: int, minimum: int = 3) -> int:
    k = max(minimum, int(value))
    return k if k % 2 else k + 1


def _thin(mask: np.ndarray) -> np.ndarray:
    """Zhang-Suen thinning for a single 8-connected binary component."""
    if not mask.any():
        return np.zeros_like(mask, dtype=np.uint8)
    sk = cv2.copyMakeBorder((mask > 0).astype(np.uint8), 1, 1, 1, 1,
                            cv2.BORDER_CONSTANT, value=0)
    for _ in range(400):
        changed = False
        for sub in (0, 1):
            p2 = np.roll(sk, -1, 0)
            p3 = np.roll(np.roll(sk, -1, 0), 1, 1)
            p4 = np.roll(sk, 1, 1)
            p5 = np.roll(np.roll(sk, 1, 0), 1, 1)
            p6 = np.roll(sk, 1, 0)
            p7 = np.roll(np.roll(sk, 1, 0), -1, 1)
            p8 = np.roll(sk, -1, 1)
            p9 = np.roll(np.roll(sk, -1, 0), -1, 1)
            ps = [p2, p3, p4, p5, p6, p7, p8, p9]
            b = sum(ps)
            a = np.zeros_like(sk, dtype=np.int16)
            seq = ps + [p2]
            for i in range(8):
                a = a + ((seq[i] == 0) & (seq[i + 1] == 1)).astype(np.int16)
            if sub == 0:
                c = (p2 * p4 * p6 == 0) & (p4 * p6 * p8 == 0)
            else:
                c = (p2 * p4 * p8 == 0) & (p2 * p6 * p8 == 0)
            rem = (sk == 1) & (b >= 2) & (b <= 6) & (a == 1) & c
            if rem.any():
                sk[rem] = 0
                changed = True
        if not changed:
            break
    return sk[1:-1, 1:-1]


def _border_anchors(comp: np.ndarray, min_run_px: int) -> list[tuple[int, int]]:
    """Return (y,x) centers of horizontal/vertical road border contacts."""
    h, w = comp.shape
    anchors: list[tuple[int, int]] = []

    def runs(arr):
        idx = np.where(arr > 0)[0]
        if idx.size == 0:
            return []
        out = []
        s = p = int(idx[0])
        for v in idx[1:]:
            v = int(v)
            if v != p + 1:
                out.append((s, p))
                s = v
            p = v
        out.append((s, p))
        return out

    for s, e in runs(comp[0, :]):
        if e - s + 1 >= min_run_px:
            anchors.append((0, (s + e) // 2))
    for s, e in runs(comp[h - 1, :]):
        if e - s + 1 >= min_run_px:
            anchors.append((h - 1, (s + e) // 2))
    for s, e in runs(comp[:, 0]):
        if e - s + 1 >= min_run_px:
            anchors.append(((s + e) // 2, 0))
    for s, e in runs(comp[:, w - 1]):
        if e - s + 1 >= min_run_px:
            anchors.append(((s + e) // 2, w - 1))
    return anchors


def _skeleton_edges(sk: np.ndarray) -> list[list[tuple[int, int]]]:
    """Trace all branches and loops of a thinned skeleton.

    Returns pixel paths as lists of (y,x).  A cycle path starts and ends at the
    same pixel.  Junction clusters may create very short connector paths; the
    caller filters them using a length threshold.
    """
    nodes = set(zip(*np.where(sk > 0)))
    if not nodes:
        return []
    cache: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def nbrs(p):
        if p not in cache:
            y, x = p
            out = []
            for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                q = (y + dy, x + dx)
                if q in nodes:
                    out.append(q)
            # A diagonal pixel pair is only a real graph edge when neither of
            # the two orthogonal corners exists; otherwise it is staircase
            # adjacency that would create false degree-3 junction pixels.
            for dy, dx in ((-1, -1), (-1, 1), (1, -1), (1, 1)):
                q = (y + dy, x + dx)
                if q in nodes and (y, x + dx) not in nodes and (y + dy, x) not in nodes:
                    out.append(q)
            cache[p] = out
        return cache[p]

    degrees = {p: len(nbrs(p)) for p in nodes}
    special = {p for p, d in degrees.items() if d != 2}
    visited: set[tuple[tuple[int, int], tuple[int, int]]] = set()

    def ekey(a, b):
        return (a, b) if a <= b else (b, a)

    edges: list[list[tuple[int, int]]] = []
    if special:
        for s in sorted(special):
            for nb in nbrs(s):
                k = ekey(s, nb)
                if k in visited:
                    continue
                visited.add(k)
                path = [s, nb]
                prev, cur = s, nb
                while True:
                    if cur in special:
                        break
                    nxts = [q for q in nbrs(cur) if q != prev]
                    if not nxts:
                        break
                    nxt = nxts[0]
                    k = ekey(cur, nxt)
                    if k in visited:
                        break
                    visited.add(k)
                    path.append(nxt)
                    prev, cur = cur, nxt
                edges.append(path)
    else:
        # A component with no degree != 2 pixels is a pure cycle.
        remaining = set(nodes)
        while remaining:
            start = min(remaining)
            nb = nbrs(start)[0]
            visited.add(ekey(start, nb))
            path = [start, nb]
            prev, cur = start, nb
            while True:
                nxts = [q for q in nbrs(cur) if q != prev]
                if not nxts:
                    break
                nxt = nxts[0]
                visited.add(ekey(cur, nxt))
                path.append(nxt)
                if nxt == start:
                    break
                prev, cur = cur, nxt
            remaining -= set(path)
            if len(path) >= 4:
                edges.append(path)
    return edges


def _path_length_px(path: list[tuple[int, int]]) -> float:
    return sum(math.hypot(path[k + 1][0] - path[k][0],
                          path[k + 1][1] - path[k][1])
               for k in range(len(path) - 1))


def _fill_small_holes(mask: np.ndarray, max_area_px: float) -> np.ndarray:
    """Fill enclosed background holes up to max_area_px; keep border/open areas."""
    if max_area_px <= 0:
        return mask
    hgt, wid = mask.shape
    inv = (mask == 0).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(inv, 4)
    for j in range(1, n):
        x, y, w, h, area = stats[j]
        if area <= max_area_px and x > 0 and y > 0 and x + w < wid and y + h < hgt:
            mask[labels == j] = 255
    return mask


def _prune_short_leaves(sk: np.ndarray, res: float, max_leaf_m: float,
                        max_rounds: int = 80) -> np.ndarray:
    """Iteratively remove short degree-1 spurs caused by edge noise/holes."""
    if max_leaf_m <= 0:
        return sk
    out = (sk > 0).astype(np.uint8).copy()
    for _ in range(max_rounds):
        edges = _skeleton_edges(out)
        nodes = set(zip(*np.where(out > 0)))
        if not nodes:
            break
        cache: dict[tuple[int, int], list[tuple[int, int]]] = {}

        def nbrs(p):
            if p not in cache:
                y, x = p
                qs = []
                for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    q = (y + dy, x + dx)
                    if q in nodes:
                        qs.append(q)
                for dy, dx in ((-1, -1), (-1, 1), (1, -1), (1, 1)):
                    q = (y + dy, x + dx)
                    if q in nodes and (y, x + dx) not in nodes and (y + dy, x) not in nodes:
                        qs.append(q)
                cache[p] = qs
            return cache[p]

        deg = {p: len(nbrs(p)) for p in nodes}
        remove: set[tuple[int, int]] = set()
        for path in edges:
            if len(path) < 2 or path[0] == path[-1]:
                continue
            a, b = path[0], path[-1]
            da, db = deg.get(a, 0), deg.get(b, 0)
            if not ((da == 1) ^ (db == 1) or (da == 1 and db == 1)):
                continue
            if _path_length_px(path) * res >= max_leaf_m:
                continue
            if da == 1 and db == 1:
                remove.update(path)
            elif da == 1:
                remove.update(path[:-1])  # keep junction endpoint
            else:
                remove.update(path[1:])
        if not remove:
            break
        for p in remove:
            out[p] = 0
    return out


def _vectorize_path(path: list[tuple[int, int]], store: RasterStore,
                    simplify_m: float, closed: bool,
                    centerline_smooth_m: float = 0.0) -> list[list[float]] | None:
    if closed and len(path) > 1 and path[0] == path[-1]:
        src = path[:-1]
    else:
        src = path
    if len(src) < (3 if closed else 2):
        return None
    coords = np.array([(x, y) for y, x in src], dtype=np.float32)
    win = _odd(int(round(float(centerline_smooth_m) / store.resolution)), 3)
    if win >= 3 and len(coords) >= 3:
        half = win // 2
        if closed:
            padded = np.vstack([coords[-half:], coords, coords[:half]])
        else:
            padded = np.vstack([np.repeat(coords[:1], half, axis=0), coords,
                                np.repeat(coords[-1:], half, axis=0)])
        kernel = np.ones(win, dtype=np.float32) / float(win)
        coords = np.column_stack([
            np.convolve(padded[:, 0], kernel, mode="valid")[:len(coords)],
            np.convolve(padded[:, 1], kernel, mode="valid")[:len(coords)],
        ]).astype(np.float32)
    arr = coords.reshape(-1, 1, 2)
    eps = max(1.0, simplify_m / store.resolution)
    ap = cv2.approxPolyDP(arr, eps, closed).reshape(-1, 2)
    if closed and len(ap) >= 2 and np.linalg.norm(ap[0] - ap[-1]) < 1e-6:
        ap = ap[:-1]
    if len(ap) < (3 if closed else 2):
        return None
    return [[round(store.west + float(x) * store.resolution, 2),
             round(store.north - float(y) * store.resolution, 2)]
            for x, y in ap]


def detect_roads(store: RasterStore, profile: dict, *,
                 min_confidence: float = 0.0,
                 max_features: int | None = None) -> list[dict]:
    cfg = ((profile.get("detection", {}) or {}).get("road", {}) or {})
    asphalt = cfg.get("asphalt_hsv", {}) or {}
    v_min = float(asphalt.get("value_min", 65))
    v_max = float(asphalt.get("value_max", 175))
    s_max = float(asphalt.get("saturation_max", 65))
    exg_max = float(cfg.get("max_excess_green", 15.0))
    min_blue_red = float(cfg.get("min_blue_red", 0.0))
    close_px = _odd(int(cfg.get("close_px", 7)))
    open_px = _odd(int(cfg.get("open_px", 5)))
    min_width_m = float(cfg.get("min_width_m", 2.0))
    min_area_m2 = float(cfg.get("min_area_m2", 20.0))
    min_branch_m = float(cfg.get("min_branch_length_m", 2.0))
    min_loop_m = float(cfg.get("min_loop_length_m", 3.0))
    prune_leaf_m = float(cfg.get("prune_leaf_length_m", 2.0))
    prune_leaf_width_factor = float(cfg.get("prune_leaf_width_factor", 1.0))
    smooth_m = float(cfg.get("smooth_m", 1.0))
    max_hole_area_m2 = float(cfg.get("max_hole_area_m2", 5.0))
    simplify_m = float(cfg.get("simplify_m", 0.35))
    centerline_smooth_m = float(cfg.get("centerline_smooth_m", 0.0))
    min_component_area_m2 = float(cfg.get("min_component_area_m2", 0.0))
    min_border_contacts = int(cfg.get("min_border_contacts", 0))
    borderless_min_area_m2 = float(cfg.get("borderless_min_area_m2", 0.0))
    limit = int(max_features if max_features is not None else cfg.get("max_features", 500))
    if limit <= 0:
        return []
    res = store.resolution
    min_run_px = max(3, int(round(min_width_m / res)))
    min_area_px = max(4.0, min_area_m2 / (res * res))

    hsv = cv2.cvtColor(store.dom, cv2.COLOR_RGB2HSV)
    _h, s, v = cv2.split(hsv)
    rr = store.dom[:, :, 0].astype(np.int16)
    gg = store.dom[:, :, 1].astype(np.int16)
    bb = store.dom[:, :, 2].astype(np.int16)
    excess_green = 2 * gg - rr - bb
    blue_red = bb - rr
    mask = ((v >= v_min) & (v <= v_max) & (s <= s_max)
            & (excess_green <= exg_max) & (blue_red >= min_blue_red)
            & store.valid).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((close_px, close_px), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((open_px, open_px), np.uint8))
    mask = _fill_small_holes(mask, max_hole_area_m2 / (res * res))
    if smooth_m > 0:
        k = _odd(int(round(smooth_m / res)), 3)
        if k >= 3:
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE,
                                    cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
            ko = _odd(max(3, k // 2), 3)
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN,
                                    cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ko, ko)))
    if cv2.countNonZero(mask) == 0:
        return []
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)

    raw_features: list[dict] = []
    for i in range(1, n):
        if int(stats[i, cv2.CC_STAT_AREA]) < min_area_px:
            continue
        comp = (labels == i).astype(np.uint8)
        anchors = _border_anchors(comp, min_run_px)
        area_m2 = float(comp.sum()) * res * res
        if len(anchors) < min_border_contacts and area_m2 < borderless_min_area_m2:
            continue
        if area_m2 < min_component_area_m2:
            continue
        dist = cv2.distanceTransform((comp > 0).astype(np.uint8), cv2.DIST_L2, 5)
        raw_sk = _thin(comp)
        raw_nodes = raw_sk > 0
        if not raw_nodes.any():
            continue
        median_width = 2.0 * float(np.median(dist[raw_nodes])) * res
        prune_effective = max(prune_leaf_m, median_width * prune_leaf_width_factor)
        sk = _prune_short_leaves(raw_sk, res, prune_effective)
        edges = _skeleton_edges(sk)
        if not edges:
            continue
        for path in edges:
            closed = len(path) > 2 and path[0] == path[-1]
            length_m = _path_length_px(path) * res
            if length_m < (min_loop_m if closed else min_branch_m):
                continue
            points = _vectorize_path(path, store, simplify_m, closed, centerline_smooth_m)
            if points is None:
                continue
            vals = [dist[p] for p in path]
            width_m = 2.0 * float(np.median(vals)) * res
            if width_m < min_width_m:
                continue
            width_score = float(np.clip((width_m - min_width_m) / max(min_width_m, 1.0), 0.0, 1.0))
            length_score = float(np.clip(length_m / 100.0, 0.0, 1.0))
            confidence = round(min(0.95, 0.50 + 0.25 * width_score + 0.15 * length_score), 3)
            if confidence < min_confidence:
                continue
            feature = {
                "id": "",
                "class": "road",
                "confidence": confidence,
                "geometry": {"type": "polyline", "points": points},
                "length_m": round(length_m, 2),
                "attributes": {
                    "average_width_m": round(width_m, 2),
                    "component_area_m2": round(area_m2, 2),
                    "border_contacts": len(anchors),
                    "closed_loop": bool(closed),
                    "skeleton_pixels": len(path),
                },
                "source": "road.asphalt_skeleton_graph",
            }
            if closed:
                feature["closed"] = True
            raw_features.append(feature)

    raw_features.sort(key=lambda f: (-f["confidence"], -f["length_m"]))
    raw_features = raw_features[:limit]
    for idx, feature in enumerate(raw_features, 1):
        feature["id"] = f"R{idx:04d}"
    return raw_features
