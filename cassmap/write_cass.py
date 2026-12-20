# -*- coding: utf-8 -*-
"""Plan and execute rule-driven entity drawing through a pluggable drawer.

This module is independent of the desktop/CASS provider. The CLI supplies a
drawer that calls casscli.entities; tests can supply an in-memory fake.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path

from . import rules as rules_mod


class WriteError(ValueError):
    """Raised when a feature set cannot be planned for CASS drawing."""


def load_feature_file(path: str | Path) -> list[dict]:
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise WriteError(f"feature file not found: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        raise WriteError(f"cannot read feature file {p}: {e}") from e
    if isinstance(data, dict):
        features = data.get("features")
        if not isinstance(features, list):
            raise WriteError("feature JSON must contain a features list")
    elif isinstance(data, list):
        features = data
    else:
        raise WriteError("feature JSON must be an object with features or a feature list")
    return [f for f in features if isinstance(f, dict)]


def _xy(point) -> tuple[float, float]:
    if not isinstance(point, (list, tuple)) or len(point) < 2:
        raise WriteError(f"invalid point: {point!r}")
    try:
        return float(point[0]), float(point[1])
    except (TypeError, ValueError) as e:
        raise WriteError(f"invalid point: {point!r}") from e


def _point_feature(geometry: dict) -> tuple[float, float]:
    pts = geometry.get("points")
    if not isinstance(pts, list) or not pts:
        raise WriteError("point geometry needs points: [[x,y]]")
    if isinstance(pts[0], (int, float)) and len(pts) >= 2:
        return _xy(pts)
    return _xy(pts[0])


def _polygon_centroid(points: list[tuple[float, float]]) -> tuple[float, float]:
    area = 0.0
    cx = cy = 0.0
    for i in range(len(points)):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % len(points)]
        cross = x1 * y2 - x2 * y1
        area += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    if abs(area) < 1e-12:
        return (sum(p[0] for p in points) / len(points),
                sum(p[1] for p in points) / len(points))
    return cx / (3.0 * area), cy / (3.0 * area)


def _point_in_polygon(x: float, y: float, points: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(points)
    j = n - 1
    for i in range(n):
        xi, yi = points[i]
        xj, yj = points[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-30) + xi):
            inside = not inside
        j = i
    return inside


def _polyline_midpoint(points: list[tuple[float, float]]) -> tuple[float, float]:
    total = sum(math.hypot(points[i + 1][0] - points[i][0],
                           points[i + 1][1] - points[i][1])
                for i in range(len(points) - 1))
    if total <= 0:
        return points[0]
    target = total / 2.0
    walked = 0.0
    for i in range(len(points) - 1):
        x1, y1 = points[i]
        x2, y2 = points[i + 1]
        seg = math.hypot(x2 - x1, y2 - y1)
        if walked + seg >= target and seg > 0:
            t = (target - walked) / seg
            return x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
        walked += seg
    return points[-1]


def _label_anchor(kind: str, points: list[tuple[float, float]],
                  height: float) -> tuple[float, float]:
    if kind == "point":
        x, y = points[0]
        return x + height * 0.8, y + height * 0.6
    if kind == "polyline":
        return _polyline_midpoint(points)
    cx, cy = _polygon_centroid(points)
    if _point_in_polygon(cx, cy, points):
        return cx, cy
    # Fall back to a fan-triangle centroid for concave footprints.
    x0, y0 = points[0]
    for i in range(1, len(points) - 1):
        x1, y1 = points[i]
        x2, y2 = points[i + 1]
        tri = [(x0, y0), (x1, y1), (x2, y2)]
        tx, ty = _polygon_centroid(tri)
        if _point_in_polygon(tx, ty, points):
            return tx, ty
    return cx, cy


def plan_features(profile: dict, features: list[dict], *,
                  labels: bool = True) -> dict:
    """Validate features and build draw/label steps using bound rule mappings."""
    bound = rules_mod.bind_features(profile, features)
    items: list[dict] = []
    counts: Counter = Counter()
    label_count = 0
    used_indices: Counter = Counter()
    for i, feature in enumerate(bound):
        class_name = str(feature.get("class") or "")
        spec = rules_mod.get_class(profile, class_name)
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict):
            raise WriteError(f"feature {feature.get('id')!r} has no geometry object")
        kind = str(geometry.get("type") or spec.get("geometry"))
        spec_geom = str(spec.get("geometry"))
        if kind != spec_geom:
            raise WriteError(f"feature {feature.get('id')!r} geometry {kind!r} != rule {spec_geom!r}")
        pts_raw = geometry.get("points")
        if kind == "point":
            x, y = _point_feature(geometry)
            points = [(x, y)]
            action = "point"
            closed = False
        else:
            if not isinstance(pts_raw, list):
                raise WriteError(f"feature {feature.get('id')!r} geometry points must be a list")
            points = [_xy(p) for p in pts_raw]
            if kind == "polyline" and len(points) < 2:
                raise WriteError(f"feature {feature.get('id')!r} polyline needs >= 2 points")
            if kind == "polygon" and len(points) < 3:
                raise WriteError(f"feature {feature.get('id')!r} polygon needs >= 3 points")
            action = "line"
            closed = bool(feature.get("closed", spec.get("closed")))
        counts[class_name] += 1
        item = {
            "id": feature.get("id"),
            "class": class_name,
            "action": action,
            "feature_code": spec.get("feature_code"),
            "geometry": kind,
            "closed": closed,
            "points": [[round(x, 10), round(y, 10)] for x, y in points],
            "confidence": feature.get("confidence"),
        }
        hole_items: list[dict] = []
        if kind == "polygon":
            holes_raw = geometry.get("holes") or []
            if not isinstance(holes_raw, list):
                raise WriteError(f"feature {feature.get('id')!r} holes must be a list")
            for hole_index, hole_raw in enumerate(holes_raw):
                if not isinstance(hole_raw, list):
                    raise WriteError(f"feature {feature.get('id')!r} hole must be a point list")
                hpoints = [_xy(p) for p in hole_raw]
                if len(hpoints) < 3:
                    raise WriteError(f"feature {feature.get('id')!r} hole needs >= 3 points")
                hole_items.append({
                    "id": f"{feature.get('id')}:hole{hole_index + 1}",
                    "class": class_name,
                    "action": "line",
                    "feature_code": spec.get("feature_code"),
                    "geometry": "polygon",
                    "closed": True,
                    "points": [[round(x, 10), round(y, 10)] for x, y in hpoints],
                    "confidence": feature.get("confidence"),
                    "is_hole": True,
                    "hole_index": hole_index,
                })
        item["hole_count"] = len(hole_items)
        if labels:
            label_spec = spec.get("label")
            if isinstance(label_spec, dict):
                template = str(label_spec.get("template", ""))
                layer = str(label_spec.get("layer") or "ZJ")
                try:
                    height = float(label_spec.get("height") or 2.0)
                except (TypeError, ValueError):
                    height = 2.0
                fid = str(feature.get("id") or "")
                m = re.search(r"(\d+)$", fid)
                if m:
                    index = int(m.group(1))
                else:
                    index = used_indices[class_name] + 1
                used_indices[class_name] = max(used_indices[class_name], index)
                tokens = {"id": fid or f"{class_name}{index}", "index": index,
                          "class": class_name}
                try:
                    text = template.format(**tokens)
                except Exception as e:  # noqa: BLE001
                    raise WriteError(f"label template failed for {fid!r}: {e}") from e
                lx, ly = _label_anchor(kind, points, height)
                item["label"] = {"text": text, "x": round(lx, 5), "y": round(ly, 5),
                                 "height": height, "layer": layer}
                label_count += 1
        items.append(item)
        items.extend(hole_items)
    return {
        "ok": True,
        "feature_count": len(bound),
        "label_count": label_count,
        "counts": dict(counts),
        "draw_item_count": len(items),
        "hole_count": sum(1 for item in items if item.get("is_hole")),
        "items": items,
    }


def execute_plan(plan: dict, drawer) -> dict:
    """Execute a plan with an object implementing draw_line/draw_point/draw_text."""
    features_out: list[dict] = []
    labels_out: list[dict] = []
    drawn = 0
    labels_drawn = 0
    holes_drawn = 0
    for item in plan.get("items", []):
        points = item.get("points") or []
        try:
            if item.get("action") == "point":
                x, y = points[0]
                res = drawer.draw_point(item["feature_code"], float(x), float(y))
            else:
                res = drawer.draw_line(item["feature_code"], points, bool(item.get("closed")))
        except Exception as e:  # noqa: BLE001
            res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        features_out.append({"id": item.get("id"), "class": item.get("class"),
                             "action": item.get("action"), "result": res})
        if res.get("ok"):
            drawn += 1
            if item.get("is_hole"):
                holes_drawn += 1
        label = item.get("label")
        if label and res.get("ok"):
            try:
                lres = drawer.draw_text(label["text"], float(label["x"]), float(label["y"]),
                                        float(label["height"]), label["layer"])
            except Exception as e:  # noqa: BLE001
                lres = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            labels_out.append({"id": item.get("id"), "class": item.get("class"),
                               "text": label["text"], "result": lres})
            if lres.get("ok"):
                labels_drawn += 1
    ok = all(r.get("result", {}).get("ok") for r in features_out) and \
         all(r.get("result", {}).get("ok") for r in labels_out)
    return {
        "ok": bool(ok),
        "feature_count": plan.get("feature_count", len(features_out)),
        "label_count": len(labels_out),
        "draw_item_count": len(features_out),
        "drawn": drawn,
        "holes_drawn": holes_drawn,
        "labels_drawn": labels_drawn,
        "counts": plan.get("counts", {}),
        "results": features_out,
        "labels": labels_out,
    }
