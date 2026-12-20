# -*- coding: utf-8 -*-
"""Offline synthetic test for road centerline extraction and map extract."""
import json
import shutil
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cassmap import extract  # noqa: E402
from cassmap.detect.common import load_store  # noqa: E402
from cassmap.detect.road import detect_roads  # noqa: E402


def make_road_dom_dir(base: Path) -> Path:
    dom_dir = base / "dom"
    dom_dir.mkdir(parents=True, exist_ok=True)
    h = w = 120
    res = 1.0
    rgb = np.zeros((h, w, 3), dtype=np.uint8)
    rgb[:, :] = (60, 120, 60)
    rgb[50:70, :] = (80, 80, 80)      # east-west road
    rgb[:, 50:70] = (80, 80, 80)      # north-south road
    dsm = np.full((h, w), 10.0, dtype=np.float32)
    valid = np.ones((h, w), dtype=np.uint8) * 255
    Image.fromarray(rgb, mode="RGB").save(dom_dir / "dom.png")
    Image.fromarray(valid, mode="L").save(dom_dir / "dom_valid.png")
    np.save(dom_dir / "dsm.npy", dsm)
    bounds = {"west": 0.0, "south": 0.0, "east": 120.0, "north": 120.0}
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
    tmp = base / "_road_test"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        dom_dir = make_road_dom_dir(tmp)
        store = load_store(dom_dir)
        found = detect_roads(store, extract.rules_mod.load_profile())
        assert len(found) >= 2, found
        assert all(f["class"] == "road" for f in found)
        assert all(f["geometry"]["type"] == "polyline" for f in found)
        assert all(len(f["geometry"]["points"]) >= 2 for f in found)
        assert all(f["attributes"]["average_width_m"] > 2.0 for f in found), found
        assert all(f["confidence"] > 0.5 for f in found), found
        out = tmp / "features.json"
        result = extract.extract_map(dom_dir, out, kinds="road")
        assert result["ok"] and result["counts"]["road"] == len(found), result
        saved = json.loads(out.read_text(encoding="utf-8"))
        assert all(f["cass"]["feature_code"] == "164400" for f in saved["features"])
        assert all(f["cass"]["geometry"] == "polyline" for f in saved["features"])
        print("MAP_ROAD_OFFLINE_OK", len(found))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
