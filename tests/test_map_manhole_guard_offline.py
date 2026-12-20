# -*- coding: utf-8 -*-
"""Offline guard: coarse DOMs must not emit noise circles as manholes."""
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


def make_coarse_dom(base: Path) -> Path:
    dom_dir = base / "dom"
    dom_dir.mkdir(parents=True, exist_ok=True)
    h = w = 100
    res = 0.2
    rgb = np.full((h, w, 3), 110, dtype=np.uint8)
    cv2.circle(rgb, (50, 50), 3, (220, 220, 220), -1)
    cv2.circle(rgb, (50, 50), 3, (30, 30, 30), 1)
    dsm = np.full((h, w), 10.0, dtype=np.float32)
    valid = np.ones((h, w), dtype=np.uint8) * 255
    Image.fromarray(rgb, mode="RGB").save(dom_dir / "dom.png")
    Image.fromarray(valid, mode="L").save(dom_dir / "dom_valid.png")
    np.save(dom_dir / "dsm.npy", dsm)
    bounds = {"west": 0.0, "south": 0.0, "east": 20.0, "north": 20.0}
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
    tmp = base / "_manhole_guard_test"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        dom_dir = make_coarse_dom(tmp)
        store = load_store(dom_dir)
        found = detect_manholes(store, extract.rules_mod.load_profile())
        assert found == [], found
        out = tmp / "features.json"
        result = extract.extract_map(dom_dir, out, kinds="manhole")
        assert result["ok"] and result["counts"]["manhole"] == 0, result
        print("MAP_MANHOLE_GUARD_OFFLINE_OK")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
