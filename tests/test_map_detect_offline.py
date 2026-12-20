# -*- coding: utf-8 -*-
"""Offline synthetic DOM/DSM test for building detection and `map extract`."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cassmap import extract, rules  # noqa: E402
from cassmap.detect.building import detect_buildings  # noqa: E402
from cassmap.detect.common import load_store  # noqa: E402


def make_dom_dir(base: Path) -> Path:
    dom_dir = base / "dom"
    dom_dir.mkdir(parents=True, exist_ok=True)
    h = w = 100
    res = 0.5
    west, north = 0.0, 50.0
    rgb = np.zeros((h, w, 3), dtype=np.uint8)
    rgb[:, :] = (60, 120, 60)  # green ground, excluded by roof colour threshold
    dsm = np.full((h, w), 10.0, dtype=np.float32)
    # A 15 m x 20 m white roof, elevated 5 m above the surrounding ground.
    rgb[10:40, 10:50] = (250, 250, 250)
    dsm[10:40, 10:50] = 15.0
    # A white road at ground elevation: bright but not elevated.
    rgb[80:90, :] = (250, 250, 250)
    valid = np.ones((h, w), dtype=np.uint8) * 255
    Image.fromarray(rgb, mode="RGB").save(dom_dir / "dom.png")
    Image.fromarray(valid, mode="L").save(dom_dir / "dom_valid.png")
    np.save(dom_dir / "dsm.npy", dsm)
    bounds = {"west": west, "south": 0.0, "east": 50.0, "north": north}
    manifest = {
        "dom": {"file": "dom.png", "width": w, "height": h,
                "resolution_m": res, "bounds": bounds, "valid_mask": "dom_valid.png"},
        "dsm": {"file": "dsm.npy", "resolution_m": res, "bounds": bounds, "nodata": -9999.0},
    }
    (dom_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return dom_dir


def main():
    base = ROOT / ".workspace"
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / "_detect_test"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        dom_dir = make_dom_dir(tmp)
        store = load_store(dom_dir)
        profile = rules.load_profile()
        found = detect_buildings(store, profile)
        assert len(found) == 1, found
        f = found[0]
        assert f["class"] == "building" and f["id"] == "B0001", f
        assert f["geometry"]["type"] == "polygon" and len(f["geometry"]["points"]) >= 4, f
        assert 250 <= f["area_m2"] <= 350, f
        assert f["attributes"]["height_above_ring_m"] >= 2.0, f
        assert f["confidence"] >= 0.5, f
        # The white road component must be rejected by the DSM height test.
        assert f["attributes"]["touches_border"] is False, f

        out = tmp / "features.json"
        result = extract.extract_map(dom_dir, out, kinds="building")
        assert result["ok"] and result["counts"]["building"] == 1, result
        saved = json.loads(out.read_text(encoding="utf-8"))
        assert saved["features"][0]["cass"]["feature_code"] == "141101"
        assert saved["features"][0]["cass"]["closed"] is True

        split_out = tmp / "split-features.json"
        split = extract.extract_map(
            dom_dir, split_out,
            rules_file=rules.builtin_drawing_profile_path(),
            extraction_file=rules.builtin_extraction_profile_path(),
            kinds="building",
        )
        assert split["ok"] and split["counts"]["building"] == 1, split
        assert split["rules"]["profile"] == "drawing_cass10.1", split
        assert split["extraction"]["profile"] == "extraction_cass10.1", split
        split_saved = json.loads(split_out.read_text(encoding="utf-8"))
        assert split_saved["features"][0]["cass"]["feature_code"] == "141101"

        cli_out = tmp / "cli-features.json"
        p = subprocess.run(
            [sys.executable, "-m", "casscli", "map", "extract",
             "--dom", str(dom_dir), "--out", str(cli_out), "--kinds", "building"],
            cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8",
        )
        assert p.returncode == 0, p.stderr
        cli = json.loads(p.stdout)
        assert cli["ok"] and cli["counts"]["building"] == 1, cli
        assert cli_out.is_file()

        split_cli_out = tmp / "split-cli-features.json"
        p = subprocess.run(
            [sys.executable, "-m", "casscli", "map", "extract",
             "--dom", str(dom_dir), "--out", str(split_cli_out), "--kinds", "building",
             "--rules", str(rules.builtin_drawing_profile_path()),
             "--extraction", str(rules.builtin_extraction_profile_path())],
            cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8",
        )
        assert p.returncode == 0, p.stderr
        split_cli = json.loads(p.stdout)
        assert split_cli["ok"] and split_cli["counts"]["building"] == 1, split_cli
        assert split_cli_out.is_file()

        print("MAP_DETECT_OFFLINE_OK")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
