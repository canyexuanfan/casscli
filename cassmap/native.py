# -*- coding: utf-8 -*-
"""Native CASS3D elevation export into an existing DOM/DSM package.

The installed CASS3D exposes native elevation queries but no model-to-raster writer.
This module therefore samples native elevations on the exact DOM pixel-centre
grid and writes a replacement DSM package, keeping the DOM texture output from
the mesh renderer.  The native-DSM provenance is recorded in the manifest.
"""
from __future__ import annotations

import copy
import json
import shutil
import time
from pathlib import Path

import numpy as np
from PIL import Image

from .detect.common import load_store
from .dom import _height_preview, _write_world


class NativeDsmError(ValueError):
    """Raised when a native DSM export cannot be completed."""


def _dom_valid_mask(store) -> np.ndarray:
    dom_meta = store.manifest.get("dom", {}) or {}
    name = dom_meta.get("valid_mask")
    base = store.dom_dir
    if base and name:
        p = base / str(name)
        if p.is_file():
            try:
                arr = np.asarray(Image.open(p).convert("L"))
                if arr.shape == store.dsm.shape:
                    return arr > 0
            except Exception:  # noqa: BLE001
                pass
    return store.valid


def export_native_dsm(dom_dir: str | Path, out_dir: str | Path, sampler,
                      *, model: str | None = None) -> dict:
    """Sample native heights at DOM pixel centres and publish a DSM package.

    ``sampler(points)`` must return a list of dicts with ``ok`` and ``z`` keys,
    one per ``[x, y]`` point, preserving order.
    """
    store = load_store(dom_dir)
    valid = _dom_valid_mask(store)
    rows, cols = np.where(valid)
    if rows.size == 0:
        raise NativeDsmError("DOM has no valid pixels to sample")
    res = store.resolution
    west, north = store.west, store.north
    xs = west + (cols.astype(np.float64) + 0.5) * res
    ys = north - (rows.astype(np.float64) + 0.5) * res
    points = [[float(x), float(y)] for x, y in zip(xs, ys)]

    started = time.perf_counter()
    results = sampler(points)
    if not isinstance(results, (list, tuple)) or len(results) != len(points):
        raise NativeDsmError(
            f"sampler returned {len(results) if isinstance(results, list) else 'non-list'} results; "
            f"expected {len(points)}"
        )
    nodata = float(store.nodata)
    z = np.full((store.height, store.width), nodata, dtype=np.float32)
    failures = 0
    for i, item in enumerate(results):
        if not isinstance(item, dict) or not item.get("ok"):
            failures += 1
            continue
        try:
            value = float(item.get("z"))
        except (TypeError, ValueError):
            failures += 1
            continue
        if not np.isfinite(value) or value == nodata:
            failures += 1
            continue
        z[int(rows[i]), int(cols[i])] = value
    sampled = int(rows.size - failures)
    if sampled == 0:
        raise NativeDsmError("native sampler returned no valid elevations")
    seconds = round(time.perf_counter() - started, 3)

    out = Path(out_dir).expanduser().resolve()
    same_dir = out == store.dom_dir
    out.mkdir(parents=True, exist_ok=True)
    dom_meta = copy.deepcopy(store.manifest.get("dom", {}) or {})
    if store.dom_dir and not same_dir:
        for key in ("file", "valid_mask", "world_file"):
            name = dom_meta.get(key)
            if not name:
                continue
            src = store.dom_dir / str(name)
            if src.is_file():
                shutil.copy2(src, out / src.name)
        dom_json = store.dom_dir / "dom.json"
        if dom_json.is_file():
            shutil.copy2(dom_json, out / "dom.json")
    if not dom_meta.get("valid_mask") or not (out / str(dom_meta["valid_mask"])).is_file():
        Image.fromarray((valid.astype(np.uint8) * 255), mode="L").save(out / "dom_valid.png")
        dom_meta["valid_mask"] = "dom_valid.png"

    np.save(out / "dsm.npy", z)
    valid_z = np.isfinite(z) & (z != nodata) & valid
    zmin = float(z[valid_z].min())
    zmax = float(z[valid_z].max())
    zmean = float(z[valid_z].mean())
    _height_preview(z, valid_z, zmin, zmax).save(out / "dsm_preview.png")
    _write_world(out / "dsm.pgw", res, west, north)

    source = {
        "engine": "cass3d_native_getz",
        "sampler": "native getZ",
        "model": str(model) if model else None,
        "points_requested": int(rows.size),
        "points_ok": sampled,
        "points_failed": int(failures),
        "seconds": seconds,
        "dom_source": dom_meta.get("source"),
    }
    old_dsm = copy.deepcopy(store.manifest.get("dsm", {}) or {})
    dsm_meta = dict(old_dsm)
    dsm_meta.update({
        "schema_version": 1,
        "type": "dsm",
        "file": "dsm.npy",
        "preview": "dsm_preview.png",
        "world_file": "dsm.pgw",
        "width": store.width,
        "height": store.height,
        "resolution_m": res,
        "bounds": store.bounds,
        "origin": dom_meta.get("origin", old_dsm.get("origin")),
        "srs": dom_meta.get("srs", old_dsm.get("srs")),
        "nodata": nodata,
        "unit": "metre",
        "elevation_min": zmin,
        "elevation_max": zmax,
        "elevation_mean": zmean,
        "valid_pixels": int(valid_z.sum()),
        "source": source,
    })
    manifest = copy.deepcopy(store.manifest)
    manifest["dom"] = dom_meta
    manifest["dsm"] = dsm_meta
    manifest["native_dsm"] = {"source": source}

    # Compare against the original DSM at overlapping valid pixels.
    old = store.dsm
    old_valid = np.isfinite(old) & (old != nodata) & valid
    common = old_valid & valid_z
    comparison: dict = {"common_pixels": int(common.sum())}
    if common.any():
        diffs = (z[common] - old[common]).astype(np.float64)
        comparison.update({
            "median_abs_diff_m": round(float(np.median(np.abs(diffs))), 4),
            "p95_abs_diff_m": round(float(np.percentile(np.abs(diffs), 95)), 4),
            "max_abs_diff_m": round(float(np.max(np.abs(diffs))), 4),
            "mean_signed_diff_m": round(float(np.mean(diffs)), 4),
        })
    manifest["native_dsm"]["comparison"] = comparison

    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "dsm.json").write_text(json.dumps(dsm_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    report = {
        "ok": True,
        "out_dir": str(out),
        "source_dom": str(store.dom_dir),
        "points_requested": int(rows.size),
        "points_ok": sampled,
        "points_failed": int(failures),
        "seconds": seconds,
        "elevation_min": zmin,
        "elevation_max": zmax,
        "elevation_mean": zmean,
        "valid_pixels": int(valid_z.sum()),
        "comparison": comparison,
        "source": source,
    }
    (out / "native_dsm_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
