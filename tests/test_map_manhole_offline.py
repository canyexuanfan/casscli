# -*- coding: utf-8 -*-
"""Offline synthetic circle test for manhole detection and map extract."""
import json
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cassmap import extract  # noqa: E402
from cassmap.detect.common import load_store  # noqa: E402
from cassmap.detect.manhole import detect_manholes  # noqa: E402


def make_manhole_dom_dir(base: Path) -> Path:
    dom_dir = base / "dom"
    dom_dir.mkdir(parents=True, exist_ok=True)
    h = w = 200
    res = 0.05
    rng = np.random.default_rng(7)
    rgb = np.clip(110 + rng.integers(-8, 9, size=(h, w, 3)), 0, 255).astype(np.uint8)
    cv2.circle(rgb, (100, 100), 12, (230, 230, 230), -1)
    cv2.circle(rgb, (100, 100), 12, (25, 25, 25), 2)
    cv2.circle(rgb, (100, 100), 5, (150, 150, 150), -1)
    dsm = np.full((h, w), 10.0, dtype=np.float32)
    valid = np.ones((h, w), dtype=np.uint8) * 255
    Image.fromarray(rgb, mode="RGB").save(dom_dir / "dom.png")
    Image.fromarray(valid, mode="L").save(dom_dir / "dom_valid.png")
    np.save(dom_dir / "dsm.npy", dsm)
    bounds = {"west": 0.0, "south": 0.0, "east": 10.0, "north": 10.0}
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
    tmp = base / "_manhole_test"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        dom_dir = make_manhole_dom_dir(tmp)
        store = load_store(dom_dir)
        found = detect_manholes(store, extract.rules_mod.load_profile())
        assert found, "no manhole candidate found"
        assert any(abs(f["geometry"]["points"][0][0] - 5.0) <= 0.25
                   and abs(f["geometry"]["points"][0][1] - 5.0) <= 0.25 for f in found), found
        assert all(f["class"] == "manhole" and f["geometry"]["type"] == "point" for f in found)
        out = tmp / "features.json"
        result = extract.extract_map(dom_dir, out, kinds="manhole")
        assert result["ok"] and result["counts"]["manhole"] == len(found), result
        saved = json.loads(out.read_text(encoding="utf-8"))
        assert all(f["cass"]["feature_code"] == "174900" for f in saved["features"])
        print("MAP_MANHOLE_OFFLINE_OK", len(found))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
