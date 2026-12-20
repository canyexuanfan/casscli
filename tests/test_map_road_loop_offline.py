# -*- coding: utf-8 -*-
"""Offline test: an internal closed road loop with no raster-border contacts."""
import json
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cassmap import extract, rules, write_cass  # noqa: E402
from cassmap.detect.common import load_store  # noqa: E402
from cassmap.detect.road import detect_roads  # noqa: E402


def make_loop_dom_dir(base: Path) -> Path:
    dom_dir = base / "dom"
    dom_dir.mkdir(parents=True, exist_ok=True)
    h = w = 160
    res = 1.0
    rgb = np.zeros((h, w, 3), dtype=np.uint8)
    rgb[:, :] = (60, 120, 60)
    cv2.circle(rgb, (80, 80), 50, (80, 80, 80), -1)
    cv2.circle(rgb, (80, 80), 25, (60, 120, 60), -1)
    dsm = np.full((h, w), 10.0, dtype=np.float32)
    valid = np.ones((h, w), dtype=np.uint8) * 255
    Image.fromarray(rgb, mode="RGB").save(dom_dir / "dom.png")
    Image.fromarray(valid, mode="L").save(dom_dir / "dom_valid.png")
    np.save(dom_dir / "dsm.npy", dsm)
    bounds = {"west": 0.0, "south": 0.0, "east": 160.0, "north": 160.0}
    manifest = {
        "dom": {"file": "dom.png", "width": w, "height": h,
                "resolution_m": res, "bounds": bounds, "valid_mask": "dom_valid.png"},
        "dsm": {"file": "dsm.npy", "resolution_m": res, "bounds": bounds, "nodata": -9999.0},
    }
    (dom_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return dom_dir


def main():
    base = ROOT / ".workspace"
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / "_road_loop_test"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        dom_dir = make_loop_dom_dir(tmp)
        store = load_store(dom_dir)
        profile = rules.load_profile()
        found = detect_roads(store, profile)
        assert found, "no internal road loop detected"
        loops = [f for f in found if f.get("attributes", {}).get("closed_loop")]
        assert loops, found
        assert all(f["class"] == "road" and f["geometry"]["type"] == "polyline" for f in loops)
        assert all(f.get("closed") is True for f in loops)
        assert all(f["attributes"]["border_contacts"] == 0 for f in loops)
        assert all(f["attributes"]["average_width_m"] > 2.0 for f in loops), found

        plan = write_cass.plan_features(profile, loops)
        assert any(item["closed"] for item in plan["items"]), plan

        out = tmp / "features.json"
        result = extract.extract_map(dom_dir, out, kinds="road")
        assert result["ok"] and result["counts"]["road"] == len(found), result
        saved = json.loads(out.read_text(encoding="utf-8"))
        assert any(f.get("closed") is True for f in saved["features"]), saved
        print("MAP_ROAD_LOOP_OFFLINE_OK", len(loops))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
