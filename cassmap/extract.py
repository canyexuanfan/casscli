# -*- coding: utf-8 -*-
"""Run semantic detectors on a map DOM directory and bind rules mappings."""
from __future__ import annotations

import json
from pathlib import Path

from . import rules as rules_mod
from .detect.building import detect_buildings
from .detect.common import load_store
from .detect.manhole import detect_manholes
from .detect.road import detect_roads


class ExtractError(ValueError):
    """Raised when an extraction request cannot be completed."""


def _parse_kinds(kinds) -> list[str]:
    if isinstance(kinds, str):
        out = [k.strip() for k in kinds.split(",") if k.strip()]
    else:
        out = [str(k).strip() for k in kinds if str(k).strip()]
    if not out:
        raise ExtractError("at least one kind is required")
    return out


def extract_map(dom_dir: str | Path, out_path: str | Path, *,
                rules_file: str | Path | None = None,
                extraction_file: str | Path | None = None,
                kinds="building,road,manhole", min_confidence: float = 0.0) -> dict:
    """Detect semantic features from a `map dom` output dir and write feature JSON."""
    kind_list = _parse_kinds(kinds)
    unsupported = [k for k in kind_list if k not in ("building", "road", "manhole")]
    if unsupported:
        raise ExtractError(
            "detector not implemented yet: " + ", ".join(unsupported)
            + "; currently supported: building, road, manhole"
        )
    store = load_store(dom_dir)
    profile = rules_mod.load_profile(rules_file)
    report = rules_mod.validate_profile(profile)
    if not report.get("ok"):
        raise ExtractError("rule profile invalid: " + "; ".join(report.get("errors", [])))
    extraction_profile = profile
    if extraction_file:
        extraction_profile = rules_mod.load_profile(extraction_file)
        ereport = rules_mod.validate_extraction_profile(extraction_profile)
        if not ereport.get("ok"):
            raise ExtractError("extraction profile invalid: "
                               + "; ".join(ereport.get("errors", [])))
    detector_profile = {"detection": extraction_profile.get("detection", {}) or {}}

    counts: dict[str, int] = {}
    features: list[dict] = []
    if "building" in kind_list:
        found = detect_buildings(store, detector_profile, min_confidence=min_confidence)
        counts["building"] = len(found)
        features.extend(found)
    if "road" in kind_list:
        found = detect_roads(store, detector_profile, min_confidence=min_confidence)
        counts["road"] = len(found)
        features.extend(found)
    if "manhole" in kind_list:
        found = detect_manholes(store, detector_profile, min_confidence=min_confidence)
        counts["manhole"] = len(found)
        features.extend(found)

    bound = rules_mod.bind_features(profile, features)
    out = Path(out_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    result = {
        "ok": True,
        "schema_version": 1,
        "source": {
            "dom_dir": str(store.dom_dir) if store.dom_dir else None,
            "resolution_m": store.resolution,
            "bounds": store.bounds,
            "width": store.width,
            "height": store.height,
        },
        "rules": {
            "profile": profile.get("profile"),
            "path": str(Path(rules_file).expanduser().resolve()) if rules_file
                    else str(rules_mod.builtin_profile_path()),
        },
        "extraction": {
            "profile": extraction_profile.get("profile"),
            "path": str(Path(extraction_file).expanduser().resolve()) if extraction_file
                    else (str(Path(rules_file).expanduser().resolve()) if rules_file
                          else str(rules_mod.builtin_profile_path())),
        },
        "kinds": kind_list,
        "min_confidence": float(min_confidence),
        "counts": counts,
        "features": bound,
        "warnings": [],
        "feature_file": str(out),
    }
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
