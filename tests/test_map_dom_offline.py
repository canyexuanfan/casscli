# -*- coding: utf-8 -*-
"""Offline synthetic-mesh test for cassmap.dom and the `map dom` CLI.

Run:
    python tests/test_map_dom_offline.py
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cassmap import dom  # noqa: E402


def make_mesh(tmp: Path) -> Path:
    prod = tmp / "Production_3"
    tile = prod / "Data" / "Tile_+000_+000"
    tile.mkdir(parents=True, exist_ok=True)
    (prod / "metadata.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ModelMetadata version="1"><SRS>TEST_SRS</SRS>'
        '<SRSOrigin>1000,2000,10</SRSOrigin></ModelMetadata>\n',
        encoding="utf-8",
    )
    Image.new("RGB", (2, 2), (10, 200, 30)).save(tile / "tex.jpg", quality=95)
    (tile / "tile.mtl").write_text(
        "newmtl mat0\nKa 1 1 1\nKd 1 1 1\nd 1\nillum 1\nmap_Kd tex.jpg\n",
        encoding="utf-8",
    )
    (tile / "tile.obj").write_text(
        "mtllib tile.mtl\n"
        "v 0 0 5\n"
        "v 20 0 5\n"
        "v 20 20 5\n"
        "v 0 20 5\n"
        "vt 0 0\n"
        "vt 1 0\n"
        "vt 1 1\n"
        "vt 0 1\n"
        "usemtl mat0\n"
        "f 1/1 2/2 3/3\n"
        "f 1/1 3/3 4/4\n",
        encoding="utf-8",
    )
    return prod


def main():
    base = ROOT / ".workspace"
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / "_dom_test"
    out_a = tmp / "out_centroid"
    out_b = tmp / "out_true"
    out_cli = tmp / "out_cli"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        prod = make_mesh(tmp)
        res = dom.export_dom(prod, out_a, resolution=2.0, texture_mode="centroid")
        assert res["ok"], res
        assert res["dsm"]["width"] == 11 and res["dsm"]["height"] == 11, res["dsm"]
        assert abs(res["dsm"]["elevation_min"] - 15.0) < 1e-4, res["dsm"]
        assert abs(res["dsm"]["elevation_max"] - 15.0) < 1e-4, res["dsm"]
        arr = np.load(out_a / "dsm.npy")
        assert arr.shape == (11, 11)
        assert abs(float(arr[5, 5]) - 15.0) < 1e-4
        assert (out_a / "dom.png").is_file()
        assert (out_a / "dom_valid.png").is_file()
        assert (out_a / "dom.pgw").is_file()
        assert (out_a / "dsm.pgw").is_file()
        assert (out_a / "manifest.json").is_file()
        world = (out_a / "dom.pgw").read_text(encoding="ascii").splitlines()
        assert len(world) == 6 and abs(float(world[0]) - 2.0) < 1e-9
        assert abs(float(world[4]) - 1001.0) < 1e-9 and abs(float(world[5]) - 2019.0) < 1e-9
        dom_img = Image.open(out_a / "dom.png").convert("RGB")
        pixel = dom_img.getpixel((5, 5))
        assert pixel[1] > 100 and pixel[0] < 100, pixel
        assert Image.open(out_a / "dom_valid.png").getpixel((5, 5)) == 255

        res2 = dom.export_dom(prod, out_b, resolution=5.0, texture_mode="true")
        assert res2["ok"], res2
        assert (out_b / "dom.png").is_file() and (out_b / "dsm.npy").is_file()
        assert Image.open(out_b / "dom.png").convert("RGB").getpixel((2, 2))[1] > 100

        p = subprocess.run(
            [sys.executable, "-m", "casscli", "map", "dom",
             "--model", str(prod), "--out", str(out_cli),
             "--resolution", "2.0", "--cols", "0", "--rows", "0"],
            cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8",
        )
        assert p.returncode == 0, p.stderr
        out = json.loads(p.stdout)
        assert out["ok"] and (out_cli / "dom.png").is_file(), out

        print("MAP_DOM_OFFLINE_OK")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
