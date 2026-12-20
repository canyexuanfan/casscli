# -*- coding: utf-8 -*-
"""Load and validate data-driven map rule profiles.

The module deliberately has no dependency on casscli or CASS automation. A caller
may pass a CASS feature catalog for an additional feature-code existence check.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
BUILTIN_PROFILE_NAME = "cass10.1"
DRAWING_PROFILE_NAME = "drawing_cass10.1"
EXTRACTION_PROFILE_NAME = "extraction_cass10.1"
ALLOWED_GEOMETRIES = {"point", "polyline", "polygon"}


class RuleError(ValueError):
    """Raised when a rule profile cannot be loaded."""


def builtin_profile_path(name: str = BUILTIN_PROFILE_NAME) -> Path:
    return Path(__file__).resolve().parent / "profiles" / f"{name}.json"


def builtin_drawing_profile_path() -> Path:
    return builtin_profile_path(DRAWING_PROFILE_NAME)


def builtin_extraction_profile_path() -> Path:
    return builtin_profile_path(EXTRACTION_PROFILE_NAME)


def load_profile(path: str | Path | None = None) -> dict:
    """Load a JSON rule profile, or the built-in CASS 10.1 profile."""
    p = Path(path).expanduser() if path else builtin_profile_path()
    if not p.is_file():
        raise RuleError(f"rule profile not found: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise RuleError(f"invalid JSON in rule profile {p}: {e}") from e
    except OSError as e:
        raise RuleError(f"cannot read rule profile {p}: {e}") from e
    if not isinstance(data, dict):
        raise RuleError(f"rule profile must be a JSON object: {p}")
    return data


def _feature_map(features: Any) -> dict[str, Any]:
    """Accept a feature list, a {code: item} mapping, or {'items': [...]}."""
    if isinstance(features, dict):
        if isinstance(features.get("items"), list):
            features = features["items"]
        else:
            return {str(k): v for k, v in features.items()}
    if not isinstance(features, list):
        raise RuleError("features must be a list or mapping")
    out = {}
    for item in features:
        if isinstance(item, dict) and item.get("code") is not None:
            out[str(item["code"])] = item
    return out


def validate_profile(data: Any, features: Any = None) -> dict:
    """Validate rule schema; optionally cross-check feature codes against a catalog."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return {"ok": False, "errors": ["profile must be a JSON object"]}

    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    if not isinstance(data.get("profile"), str) or not data.get("profile", "").strip():
        errors.append("profile must be a non-empty string")
    if not isinstance(data.get("description", ""), str):
        errors.append("description must be a string")

    classes = data.get("classes")
    if not isinstance(classes, dict) or not classes:
        errors.append("classes must be a non-empty object")
        classes = {}
    for name, spec in classes.items():
        prefix = f"classes.{name}"
        if not isinstance(name, str) or not name.strip():
            errors.append("class name must be a non-empty string")
        if not isinstance(spec, dict):
            errors.append(f"{prefix} must be an object")
            continue
        code = spec.get("feature_code")
        if not isinstance(code, str) or not code.strip():
            errors.append(f"{prefix}.feature_code must be a non-empty string")
        geometry = spec.get("geometry")
        if geometry not in ALLOWED_GEOMETRIES:
            errors.append(f"{prefix}.geometry must be one of {sorted(ALLOWED_GEOMETRIES)}")
        if not isinstance(spec.get("closed"), bool):
            errors.append(f"{prefix}.closed must be a boolean")
        label = spec.get("label")
        if label is not None:
            if not isinstance(label, dict):
                errors.append(f"{prefix}.label must be an object")
            else:
                if not isinstance(label.get("template"), str) or not label.get("template", "").strip():
                    errors.append(f"{prefix}.label.template must be a non-empty string")
                if not isinstance(label.get("layer"), str) or not label.get("layer", "").strip():
                    errors.append(f"{prefix}.label.layer must be a non-empty string")
                height = label.get("height")
                if height is not None and (not isinstance(height, (int, float)) or height <= 0):
                    errors.append(f"{prefix}.label.height must be a positive number")

    detection = data.get("detection", {})
    if detection is not None and not isinstance(detection, dict):
        errors.append("detection must be an object")

    catalog_source = None
    if features is not None:
        try:
            fmap = _feature_map(features)
        except RuleError as e:
            errors.append(str(e))
            fmap = {}
        else:
            catalog_source = "features"
            for name, spec in classes.items():
                if not isinstance(spec, dict):
                    continue
                code = spec.get("feature_code")
                if isinstance(code, str) and code.strip() and str(code) not in fmap:
                    errors.append(f"classes.{name}.feature_code {code!r} not found in feature catalog")

    return {
        "ok": not errors,
        "errors": errors,
        "schema_version": data.get("schema_version"),
        "profile": data.get("profile"),
        "class_count": len(classes),
        "feature_codes": sorted({str(s.get("feature_code")) for s in classes.values()
                                 if isinstance(s, dict) and s.get("feature_code")}),
        "catalog_source": catalog_source,
    }


def validate_extraction_profile(data: Any) -> dict:
    """Validate an extraction-only profile (DOM resolution and detector keys)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return {"ok": False, "errors": ["extraction profile must be a JSON object"]}
    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    if not isinstance(data.get("profile"), str) or not data.get("profile", "").strip():
        errors.append("profile must be a non-empty string")
    if not isinstance(data.get("description", ""), str):
        errors.append("description must be a string")
    detection = data.get("detection")
    if not isinstance(detection, dict) or not detection:
        errors.append("detection must be a non-empty object")
        detection = {}
    for key in ("building", "road", "manhole"):
        if key in detection and not isinstance(detection.get(key), dict):
            errors.append(f"detection.{key} must be an object")
    building = detection.get("building")
    if isinstance(building, dict) and "min_hole_area_m2" in building:
        value = building["min_hole_area_m2"]
        if not isinstance(value, (int, float)) or float(value) <= 0:
            errors.append("detection.building.min_hole_area_m2 must be positive")
    wall_plane = building.get("wall_plane") if isinstance(building, dict) else None
    if wall_plane is not None:
        if not isinstance(wall_plane, dict):
            errors.append("detection.building.wall_plane must be an object")
        else:
            if not isinstance(wall_plane.get("enabled"), bool):
                errors.append("detection.building.wall_plane.enabled must be a boolean")
            for field in ("boundary_m", "search_m", "angle_search_deg", "angle_tol_deg",
                          "offset_tol_m", "perp_tol_deg", "min_area_m2", "min_height_m",
                          "max_area_change"):
                if field in wall_plane and (not isinstance(wall_plane[field], (int, float))
                                             or float(wall_plane[field]) <= 0):
                    errors.append(f"detection.building.wall_plane.{field} must be positive")
    return {
        "ok": not errors,
        "errors": errors,
        "schema_version": data.get("schema_version"),
        "profile": data.get("profile"),
        "detection_keys": sorted(detection.keys()),
    }


def get_class(profile: dict, class_name: str) -> dict:
    """Return one rule mapping or raise RuleError with available class names."""
    classes = profile.get("classes") if isinstance(profile, dict) else None
    if not isinstance(classes, dict) or class_name not in classes:
        names = sorted(classes) if isinstance(classes, dict) else []
        raise RuleError(f"rule class not found: {class_name}; available: {', '.join(names)}")
    spec = classes[class_name]
    if not isinstance(spec, dict):
        raise RuleError(f"rule class is not an object: {class_name}")
    return spec


def bind_feature(profile: dict, feature: dict) -> dict:
    """Attach the CASS mapping for a detected feature's semantic class."""
    if not isinstance(feature, dict):
        raise RuleError("feature must be an object")
    class_name = feature.get("class")
    if not isinstance(class_name, str) or not class_name:
        raise RuleError("feature.class must be a non-empty string")
    spec = get_class(profile, class_name)
    geometry = feature.get("geometry")
    if isinstance(geometry, dict) and geometry.get("type"):
        if str(geometry["type"]) != str(spec.get("geometry")):
            raise RuleError(
                f"geometry mismatch for {class_name}: feature has {geometry['type']!r}, "
                f"rule has {spec.get('geometry')!r}"
            )
    out = dict(feature)
    cass = {
        "feature_code": spec.get("feature_code"),
        "geometry": spec.get("geometry"),
        "closed": spec.get("closed"),
    }
    if isinstance(spec.get("label"), dict):
        cass["label"] = copy.deepcopy(spec["label"])
    out["cass"] = cass
    return out


def bind_features(profile: dict, features: list[dict]) -> list[dict]:
    return [bind_feature(profile, feature) for feature in features]

