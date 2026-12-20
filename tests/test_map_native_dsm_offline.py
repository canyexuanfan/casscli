# -*- coding: utf-8 -*-
"""Offline test for native-DSM packaging around a pluggable getZ sampler."""
import json
import shutil
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cassmap import native  # noqa: E402


def make_dom_dir(base: Path) -> Path:
    dom_dir = base / "dom"
    dom_dir.mkdir(parents=True, exist_ok=True)
    h, w, res = 10, 20, 1.0
    west, north = 100.0, 200.0
    rgb = np.full((h, w, 3), 120, dtype=np.uint8)
    dsm = np.full((h, w), 10.0, dtype=np.float32)
    valid = np.ones((h, w), dtype=np.uint8) * 255
    Image.fromarray(rgb, mode="RGB").save(dom_dir / "dom.png")
    Image.fromarray(valid, mode="L").save(dom_dir / "dom_valid.png")
    np.save(dom_dir / "dsm.npy", dsm)
    bounds = {"west": west, "south": north - h * res, "east": west + w * res, "north": north}
    manifest = {
        "dom": {"file": "dom.png", "width": w, "height": h,
                "resolution_m": res, "bounds": bounds, "valid_mask": "dom_valid.png",
                "world_file": "dom.pgw"},
        "dsm": {"file": "dsm.npy", "width": w, "height": h,
                "resolution_m": res, "bounds": bounds, "nodata": -9999.0},
    }
    (dom_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return dom_dir


def main():
    base = ROOT / ".workspace"
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / "_native_dsm_test"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        dom_dir = make_dom_dir(tmp)
        seen = []

        def sampler(points):
            seen.extend(points)
            # Encode the exact DOM pixel-centre coordinates into z.
            return [{"ok": True, "z": (x - 100.0) + (200.0 - y)} for x, y in points]

        out = tmp / "native"
        result = native.export_native_dsm(dom_dir, out, sampler, model="FakeModel")
        assert result["ok"] and result["points_requested"] == 200, result
        assert len(seen) == 200
        assert abs(seen[0][0] - 100.5) < 1e-6 and abs(seen[0][1] - 199.5) < 1e-6, seen[0]
        z = np.load(out / "dsm.npy")
        assert abs(float(z[0, 0]) - 1.0) < 1e-5, z[0, 0]
        assert (out / "dom.png").is_file() and (out / "dom_valid.png").is_file()
        assert (out / "dsm_preview.png").is_file() and (out / "native_dsm_report.json").is_file()
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["dsm"]["source"]["engine"] == "cass3d_native_getz", manifest["dsm"]
        print("MAP_NATIVE_DSM_OFFLINE_OK")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
