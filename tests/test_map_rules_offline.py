# -*- coding: utf-8 -*-
"""Offline tests for the separated cassmap rule profile layer.

Run:
    python tests/test_map_rules_offline.py
"""
import copy
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cassmap import rules  # noqa: E402


def main():
    profile = rules.load_profile()
    report = rules.validate_profile(profile)
    assert report["ok"], report
    assert report["schema_version"] == 1
    assert report["class_count"] == 3, report

    # Separated drawing/extraction profiles must stay in sync with the
    # compatibility combined profile while each validator accepts its own role.
    drawing = rules.load_profile(rules.builtin_drawing_profile_path())
    extraction = rules.load_profile(rules.builtin_extraction_profile_path())
    assert drawing["classes"] == profile["classes"], drawing
    assert set(extraction["detection"]) == set(profile["detection"]), extraction
    for section in ("building", "road", "manhole"):
        assert section in extraction["detection"], extraction
    assert rules.validate_profile(drawing)["ok"], rules.validate_profile(drawing)
    assert rules.validate_extraction_profile(extraction)["ok"], rules.validate_extraction_profile(extraction)
    assert not rules.validate_extraction_profile(drawing)["ok"]

    assert rules.get_class(profile, "building")["feature_code"] == "141101"
    assert rules.get_class(profile, "road")["geometry"] == "polyline"
    assert rules.get_class(profile, "manhole")["geometry"] == "point"

    good = [{"code": "141101"}, {"code": "164400"}, {"code": "174900"}]
    assert rules.validate_profile(profile, features=good)["ok"]
    assert rules.validate_profile(
        profile, features={"141101": {}, "164400": {}, "174900": {}}
    )["ok"]

    bad = copy.deepcopy(profile)
    bad["classes"]["building"]["feature_code"] = "999999"
    rep = rules.validate_profile(bad, features=good)
    assert not rep["ok"] and any("not found in feature catalog" in e for e in rep["errors"]), rep

    bad = copy.deepcopy(profile)
    bad["classes"]["road"]["geometry"] = "surface"
    rep = rules.validate_profile(bad)
    assert not rep["ok"] and any(".geometry" in e for e in rep["errors"]), rep

    bad = copy.deepcopy(profile)
    bad["schema_version"] = 99
    rep = rules.validate_profile(bad)
    assert not rep["ok"] and any("schema_version" in e for e in rep["errors"]), rep

    try:
        rules.load_profile(ROOT / ".workspace" / "does-not-exist.json")
    except rules.RuleError:
        pass
    else:
        raise AssertionError("missing profile accepted")

    try:
        rules.get_class(profile, "unknown")
    except rules.RuleError:
        pass
    else:
        raise AssertionError("unknown class accepted")

    # CLI integration: JSON output, no CASS required.
    p = subprocess.run(
        [sys.executable, "-m", "casscli", "map", "rules", "validate"],
        cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8",
    )
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["ok"] and out["class_count"] == 3 and out["profile"] == "cass10.1", out

    p = subprocess.run(
        [sys.executable, "-m", "casscli", "map", "rules", "show", "--class-name", "manhole"],
        cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8",
    )
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["ok"] and out["spec"]["feature_code"] == "174900", out

    p = subprocess.run(
        [sys.executable, "-m", "casscli", "map", "rules", "validate-extraction",
         "--file", str(rules.builtin_extraction_profile_path())],
        cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8",
    )
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["ok"] and "building" in out["detection_keys"], out

    print("MAP_RULES_OFFLINE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
