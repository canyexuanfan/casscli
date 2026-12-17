# -*- coding: utf-8 -*-
"""Offline (headless) CAD operations: ezdxf for DXF, ODA File Converter for DWG<->DXF."""
from __future__ import annotations

import os
import shutil
import tempfile
import time
from collections import Counter
from pathlib import Path

from .util import CliError, file_sha256, oda_path, ok, runtime_dir


def _require_file(p: str | Path) -> Path:
    path = Path(p).expanduser().resolve()
    if not path.is_file():
        raise CliError(f"file not found: {path}")
    return path


def oda_convert(src: str | Path, dst: str | Path, fmt: str = "DXF", version: str = "ACAD2010",
                timeout: float = 300.0) -> dict:
    """Convert one DWG/DXF with ODA File Converter CLI.

    ODA works on directories, so a single file is copied into an isolated ASCII
    temp folder under <runtime>/work, converted, then moved to `dst`.
    """
    src = _require_file(src)
    fmt = fmt.upper()
    if fmt not in ("DXF", "DWG"):
        raise CliError("format must be DXF or DWG")
    exe = oda_path()
    if not exe.is_file():
        raise CliError(f"ODA File Converter not found: {exe} (set ODA_FILE_CONVERTER)")
    dst = Path(dst).expanduser().resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)

    work = runtime_dir() / "work" / f"oda-{int(time.time() * 1000)}-{os.getpid()}"
    in_dir = work / "in"
    out_dir = work / "out"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    in_name = "input" + src.suffix.lower()
    shutil.copy2(src, in_dir / in_name)
    args = [str(exe), str(in_dir), str(out_dir), version, fmt, "0", "1"]
    import subprocess

    t0 = time.time()
    try:
        cp = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                            encoding="utf-8", errors="replace")
        if cp.returncode != 0:
            raise CliError(f"ODA failed rc={cp.returncode}: {(cp.stderr or cp.stdout)[-800:]}")
        produced = list(out_dir.glob("*"))
        produced = [p for p in produced if p.suffix.lower() == "." + fmt.lower()]
        if not produced:
            raise CliError("ODA produced no output file")
        shutil.move(str(produced[0]), str(dst))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return ok({
        "input": str(src),
        "output": str(dst),
        "format": fmt,
        "version": version,
        "bytes": dst.stat().st_size,
        "seconds": round(time.time() - t0, 2),
    })


def _load_dxf(path: str | Path):
    import ezdxf

    p = _require_file(path)
    if p.suffix.lower() == ".dxf":
        return ezdxf.readfile(str(p)), None
    if p.suffix.lower() == ".dwg":
        tmp = runtime_dir() / "work" / f"read-{int(time.time() * 1000)}-{os.getpid()}.dxf"
        oda_convert(p, tmp, fmt="DXF")
        doc = ezdxf.readfile(str(tmp))
        try:
            tmp.unlink()
        except OSError:
            pass
        return doc, None
    raise CliError(f"unsupported drawing type: {p.suffix}")


def inspect(path: str, max_texts: int = 20) -> dict:
    from ezdxf import bbox

    p = _require_file(path)
    doc, _ = _load_dxf(p)
    msp = doc.modelspace()
    counts = Counter(e.dxftype() for e in msp)
    layers = sorted({e.dxf.get("layer", "0") for e in msp})
    texts = []
    for e in msp:
        if e.dxftype() == "TEXT":
            texts.append(e.dxf.text)
        elif e.dxftype() == "MTEXT":
            texts.append(e.plain_text())
        if len(texts) >= max_texts:
            break
    ext = None
    try:
        box = bbox.extents(msp)
        if box.has_data:
            ext = [round(box.extmin.x, 4), round(box.extmin.y, 4),
                   round(box.extmax.x, 4), round(box.extmax.y, 4)]
    except Exception:
        pass
    return ok({
        "path": str(p),
        "dxfversion": doc.dxfversion,
        "entity_total": sum(counts.values()),
        "entity_types": dict(counts.most_common()),
        "layer_count": len(layers),
        "layers": layers[:200],
        "extents": ext,
        "text_count": sum(1 for e in msp if e.dxftype() in ("TEXT", "MTEXT")),
        "texts_sample": texts,
        "layouts": [l.name for l in doc.layouts],
    })


def texts(path: str, limit: int = 200) -> dict:
    p = _require_file(path)
    doc, _ = _load_dxf(p)
    out = []
    for e in doc.modelspace():
        t = e.dxftype()
        if t == "TEXT":
            out.append({"type": "TEXT", "layer": e.dxf.get("layer", "0"),
                        "text": e.dxf.text, "height": round(e.dxf.height, 4),
                        "insert": [round(e.dxf.insert.x, 3), round(e.dxf.insert.y, 3)]})
        elif t == "MTEXT":
            out.append({"type": "MTEXT", "layer": e.dxf.get("layer", "0"),
                        "text": e.plain_text(), "height": round(e.dxf.char_height, 4),
                        "insert": [round(e.dxf.insert.x, 3), round(e.dxf.insert.y, 3)]})
        if len(out) >= limit:
            break
    return ok({"path": str(p), "count": len(out), "items": out})


def render(path: str, out: str, dpi: int = 120, width_in: float = 16.0) -> dict:
    """Render model space to PNG with ezdxf's matplotlib backend (verification only)."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from ezdxf.addons.drawing import RenderContext, Frontend
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend

    p = _require_file(path)
    doc, _ = _load_dxf(p)
    out_path = Path(out).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig = plt.figure(figsize=(width_in, width_in * 0.75))
    ax = fig.add_axes([0, 0, 1, 1])
    ctx = RenderContext(doc)
    backend = MatplotlibBackend(ax)
    Frontend(ctx, backend).draw_layout(doc.modelspace(), finalize=True)
    # ezdxf draw_layout(finalize=True) changes figure size; restore before saving.
    fig.set_size_inches(width_in, width_in * 0.75, forward=True)
    fig.savefig(str(out_path), dpi=dpi, facecolor="white")
    plt.close(fig)
    return ok({"input": str(p), "output": str(out_path), "bytes": out_path.stat().st_size,
               "dpi": dpi})


def doctor() -> dict:
    import ezdxf

    rt = runtime_dir()
    exe = oda_path()
    return ok({
        "ezdxf": ezdxf.__version__,
        "oda": {"path": str(exe), "exists": exe.is_file()},
        "runtime": str(rt),
        "runtime_ok": (rt / "inbox").is_dir(),
        "sha256_helper": "ready",
    })


def hash_file(path: str) -> dict:
    p = _require_file(path)
    return ok({"path": str(p), "sha256": file_sha256(p), "bytes": p.stat().st_size})
