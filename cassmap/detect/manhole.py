# -*- coding: utf-8 -*-
"""Manhole-cover candidates from high-resolution DOM imagery.

Hough circles provide candidate centres. Each candidate is scored by the
contrast between its inner disc and the surrounding ring. The detector does
not determine utility type; rule profiles map the candidates to a generic
inspection-well feature code.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from .common import RasterStore


def _circle_contrast(gray: np.ndarray, x: int, y: int, r: int,
                     res: float, ring_width_m: float) -> tuple[float, float, float] | None:
    h, w = gray.shape
    ring_px = max(3, int(round(ring_width_m / res)))
    rmax = min(max(h, w), r + 4 + ring_px)
    x0, x1 = max(0, x - rmax), min(w, x + rmax + 1)
    y0, y1 = max(0, y - rmax), min(h, y + rmax + 1)
    if x1 <= x0 or y1 <= y0:
        return None
    yy, xx = np.ogrid[y0:y1, x0:x1]
    d = np.sqrt((xx - x) ** 2 + (yy - y) ** 2)
    inner = gray[y0:y1, x0:x1][d <= max(1, r - 2)]
    ring = gray[y0:y1, x0:x1][(d >= r + 3) & (d <= r + 3 + ring_px)]
    if inner.size == 0 or ring.size == 0:
        return None
    im = float(inner.mean())
    rm = float(ring.mean())
    contrast = im - rm
    return contrast, im, rm


def _surface_context(dom: np.ndarray, valid: np.ndarray, x: int, y: int, r: int) -> dict | None:
    """Measure inner texture and surrounding paved-surface context.

    Manhole covers are metallic/dark discs with internal structure, surrounded
    by a road or paved surface.  Bright uniform discs on grass, soil or a red
    court can pass a circular Hough test; the saturation and inner texture
    checks separate those common false positives from actual covers.
    """
    h, w = dom.shape[:2]
    ring_in, ring_out = int(r * 1.5), int(r * 2.5)
    rmax = max(r + 3, ring_out + 1)
    x0, x1 = max(0, x - rmax), min(w, x + rmax + 1)
    y0, y1 = max(0, y - rmax), min(h, y + rmax + 1)
    if x1 <= x0 or y1 <= y0:
        return None
    yy, xx = np.ogrid[y0:y1, x0:x1]
    d = np.sqrt((xx - x) ** 2 + (yy - y) ** 2)
    rgb = dom[y0:y1, x0:x1].astype(np.float32)
    gray = (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2])
    inner_mask = d <= max(1, r - 2)
    outer_mask = (d >= ring_in) & (d <= ring_out)
    if not inner_mask.any() or not outer_mask.any():
        return None
    inner = gray[inner_mask]
    outer = rgb[outer_mask]
    mx = outer.max(axis=1)
    mn = outer.min(axis=1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1.0), 0.0)
    valid_frac = float(valid[y0:y1, x0:x1][outer_mask].mean())
    return {
        "inner_texture": round(float(inner.std()), 2),
        "context_saturation": round(float(sat.mean()), 4),
        "context_valid": round(valid_frac, 3),
    }


def _circle_evidence(gray: np.ndarray, edges: np.ndarray,
                     gx: np.ndarray, gy: np.ndarray, x: int, y: int, r: int) -> dict:
    """Measure circular edge closure and radial-gradient support.

    Hough circles can also lock onto round shadows or texture patterns.  These
    two geometric checks require an actual closed circular boundary: a high
    fraction of angles must have a nearby Canny edge, and Sobel gradients on the
    circle must have a radial component.
    """
    h, w = gray.shape
    covered = 0
    total = 0
    radial_vals: list[float] = []
    for k in range(96):
        a = 2.0 * math.pi * k / 96.0
        ca, sa = math.cos(a), math.sin(a)
        total += 1
        hit = False
        for rr in np.arange(max(1.0, r - 2.0), r + 2.01, 0.5):
            xi = int(round(x + rr * ca))
            yi = int(round(y + rr * sa))
            if 0 <= xi < w and 0 <= yi < h and edges[yi, xi] > 0:
                hit = True
                break
        if hit:
            covered += 1
        for rr in (max(1.0, r - 1.0), float(r), r + 1.0):
            xi = int(round(x + rr * ca))
            yi = int(round(y + rr * sa))
            if 0 <= xi < w and 0 <= yi < h:
                radial_vals.append(abs(float(gx[yi, xi]) * ca + float(gy[yi, xi]) * sa))
    return {
        "edge_closure": round(covered / max(1, total), 3),
        "radial_support": round(float(np.mean(radial_vals)) if radial_vals else 0.0, 2),
    }


def detect_manholes(store: RasterStore, profile: dict, *,
                    min_confidence: float = 0.0,
                    max_features: int | None = None) -> list[dict]:
    cfg = ((profile.get("detection", {}) or {}).get("manhole", {}) or {})
    min_radius_m = float(cfg.get("min_radius_m", 0.2))
    max_radius_m = float(cfg.get("max_radius_m", 0.6))
    min_distance_m = float(cfg.get("min_distance_m", 1.0))
    dp = float(cfg.get("dp", 1.0))
    param1 = float(cfg.get("param1", 80))
    param2 = float(cfg.get("param2", cfg.get("hough_param2", 24)))
    blur = int(cfg.get("blur_kernel", 5))
    ring_width_m = float(cfg.get("ring_width_m", 0.5))
    min_radius_px = int(cfg.get("min_radius_px", 4))
    min_edge_closure = float(cfg.get("min_edge_closure", 0.55))
    min_radial_support = float(cfg.get("min_radial_support", 25.0))
    min_inner_texture = float(cfg.get("min_inner_texture", 18.0))
    max_context_saturation = float(cfg.get("max_context_saturation", 0.18))
    min_context_valid = float(cfg.get("min_context_valid", 0.95))
    limit = int(max_features if max_features is not None else cfg.get("max_candidates", 200))
    if limit <= 0 or max_radius_m <= 0 or min_radius_m > max_radius_m:
        return []
    res = store.resolution
    raw_max_r = int(round(max_radius_m / res))
    min_r = max(min_radius_px, int(round(min_radius_m / res)))
    max_r = max(min_r, raw_max_r)
    if raw_max_r < min_radius_px:
        # Covers are only a few pixels wide on coarse DOMs; Hough results there
        # are texture artefacts rather than reliable circle boundaries.
        return []
    min_dist_px = max(1, int(round(min_distance_m / res)))

    gray = cv2.cvtColor(store.dom, cv2.COLOR_RGB2GRAY)
    if blur >= 3:
        blur = blur if blur % 2 else blur + 1
        gray = cv2.medianBlur(gray, blur)
    edges = cv2.Canny(gray, 50, 120)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    circles = cv2.HoughCircles(
        gray, cv2.HOUGH_GRADIENT, dp=dp, minDist=min_dist_px,
        param1=param1, param2=param2, minRadius=min_r, maxRadius=max_r,
    )
    if circles is None:
        return []
    raw: list[dict] = []
    for x, y, r in np.round(circles[0]).astype(int):
        if not (0 <= x < store.width and 0 <= y < store.height):
            continue
        if r < min_r or r > max_r:
            continue
        stats = _circle_contrast(gray, int(x), int(y), int(r), res, ring_width_m)
        if stats is None:
            continue
        contrast, inner_mean, ring_mean = stats
        context = _surface_context(store.dom, store.valid, int(x), int(y), int(r))
        if context is None:
            continue
        if context["context_valid"] < min_context_valid:
            continue
        if context["context_saturation"] > max_context_saturation:
            continue
        if context["inner_texture"] < min_inner_texture:
            continue
        evidence = _circle_evidence(gray, edges, gx, gy, int(x), int(y), int(r))
        if evidence["edge_closure"] < min_edge_closure:
            continue
        if evidence["radial_support"] < min_radial_support:
            continue
        contrast_score = float(np.clip(abs(contrast) / 80.0, 0.0, 1.0))
        edge_score = float(np.clip((evidence["edge_closure"] - 0.35) / 0.65, 0.0, 1.0))
        radial_score = float(np.clip(evidence["radial_support"] / 250.0, 0.0, 1.0))
        confidence = round(min(0.98, 0.35 + 0.30 * edge_score + 0.20 * radial_score
                               + 0.15 * contrast_score), 3)
        if confidence < min_confidence:
            continue
        wx, wy = store.world(float(x), float(y))
        raw.append({
            "id": "",
            "class": "manhole",
            "confidence": confidence,
            "geometry": {"type": "point", "points": [[round(wx, 2), round(wy, 2)]]},
            "attributes": {
                "radius_m": round(float(r) * res, 3),
                "inner_contrast": round(float(contrast), 2),
                "inner_gray": round(inner_mean, 2),
                "ring_gray": round(ring_mean, 2),
                "edge_closure": evidence["edge_closure"],
                "radial_support": evidence["radial_support"],
                "inner_texture": context["inner_texture"],
                "context_saturation": context["context_saturation"],
                "context_valid": context["context_valid"],
            },
            "source": "manhole.hough_circle_verified",
        })
    raw.sort(key=lambda f: -f["confidence"])
    raw = raw[:limit]
    for idx, feature in enumerate(raw, 1):
        feature["id"] = f"M{idx:04d}"
    return raw
