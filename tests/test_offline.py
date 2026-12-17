# -*- coding: utf-8 -*-
"""Self-contained offline smoke tests.

Run with:
    python tests/test_offline.py
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ezdxf  # noqa: E402

from casscli import offline  # noqa: E402


def main():
    with tempfile.TemporaryDirectory(prefix="casscli-test-") as tmp:
        dxf_path = Path(tmp) / "sample.dxf"
        doc = ezdxf.new("R2010")
        msp = doc.modelspace()
        msp.add_line((0, 0), (10, 0), dxfattribs={"layer": "TEST"})
        msp.add_text("sample", dxfattribs={"height": 2.5, "layer": "TEST"}).set_placement((0, 2))
        doc.saveas(str(dxf_path))

        result = offline.inspect(str(dxf_path), max_texts=5)
        assert result["ok"], result
        assert result["entity_total"] == 2, result
        assert result["texts_sample"] == ["sample"], result
        print("inspect ok:", result["entity_total"], "entities")

        digest = offline.hash_file(str(dxf_path))
        assert digest["ok"] and len(digest["sha256"]) == 64, digest
        print("hash ok")

    print("OFFLINE_SMOKE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
