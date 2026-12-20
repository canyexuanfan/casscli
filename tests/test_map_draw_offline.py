# -*- coding: utf-8 -*-
"""Offline rule-to-CASS draw planning/execution test using a fake drawer."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cassmap import rules, write_cass  # noqa: E402


class FakeDrawer:
    def __init__(self):
        self.calls = []

    def draw_line(self, feature_code, points, closed=False):
        self.calls.append(("line", feature_code, len(points), bool(closed)))
        return {"ok": True, "handle": f"L{len(self.calls)}"}

    def draw_point(self, feature_code, x, y):
        self.calls.append(("point", feature_code, round(x, 2), round(y, 2)))
        return {"ok": True, "handle": f"P{len(self.calls)}"}

    def draw_text(self, text, x, y, height, layer):
        self.calls.append(("text", text, layer, round(height, 2)))
        return {"ok": True, "handle": f"T{len(self.calls)}"}


def sample_features():
    return [
        {"id": "B0001", "class": "building", "confidence": 0.9,
         "geometry": {"type": "polygon", "points": [[0, 0], [10, 0], [10, 10], [0, 10]]}},
        {"id": "R0001", "class": "road", "confidence": 0.8,
         "geometry": {"type": "polyline", "points": [[0, 0], [5, 5], [10, 5]]}},
        {"id": "M0001", "class": "manhole", "confidence": 0.7,
         "geometry": {"type": "point", "points": [[3.5, 4.5]]}},
    ]


def main():
    profile = rules.load_profile()
    plan = write_cass.plan_features(profile, sample_features())
    assert plan["feature_count"] == 3 and plan["label_count"] == 3, plan
    assert plan["counts"] == {"building": 1, "road": 1, "manhole": 1}, plan
    by_id = {i["id"]: i for i in plan["items"]}
    assert by_id["B0001"]["feature_code"] == "141101" and by_id["B0001"]["closed"] is True
    assert by_id["R0001"]["feature_code"] == "164400" and by_id["R0001"]["action"] == "line"
    assert by_id["M0001"]["feature_code"] == "174900" and by_id["M0001"]["action"] == "point"
    assert by_id["B0001"]["label"]["text"] == "房屋1"
    assert by_id["R0001"]["label"]["text"] == "道路1"
    assert by_id["M0001"]["label"]["text"] == "检修井M0001"

    fake = FakeDrawer()
    executed = write_cass.execute_plan(plan, fake)
    assert executed["ok"] and executed["drawn"] == 3 and executed["labels_drawn"] == 3, executed
    assert [c[0] for c in fake.calls].count("line") == 2
    assert [c[0] for c in fake.calls].count("point") == 1
    assert [c[0] for c in fake.calls].count("text") == 3

    base = ROOT / ".workspace"
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / "_draw_test"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        tmp.mkdir(parents=True)
        fpath = tmp / "features.json"
        fpath.write_text(json.dumps({"features": sample_features()}, ensure_ascii=False), encoding="utf-8")
        p = subprocess.run(
            [sys.executable, "-m", "casscli", "map", "draw", "--features", str(fpath),
             "--dry-run"],
            cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8",
        )
        assert p.returncode == 0, p.stderr
        out = json.loads(p.stdout)
        assert out["ok"] and out["dry_run"] and out["feature_count"] == 3, out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("MAP_DRAW_OFFLINE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
