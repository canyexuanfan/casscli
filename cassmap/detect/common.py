# -*- coding: utf-8 -*-
"""Shared raster access for map feature detectors."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image


class RasterError(ValueError):
    """Raised when a DOM/DSM directory cannot be read."""


@dataclass
class RasterStore:
    dom: np.ndarray
    dsm: np.ndarray
    valid: np.ndarray
    manifest: dict
    dom_dir: Path | None = None

    @property
    def width(self) -> int:
        return int(self.dom.shape[1])

    @property
    def height(self) -> int:
        return int(self.dom.shape[0])

    @property
    def resolution(self) -> float:
        value = (self.manifest.get("dom", {}) or {}).get("resolution_m")
        if value is None:
            value = (self.manifest.get("dsm", {}) or {}).get("resolution_m")
        if value is None:
            raise RasterError("resolution_m missing in DOM/DSM manifest")
        return float(value)

    @property
    def bounds(self) -> dict:
        b = (self.manifest.get("dom", {}) or {}).get("bounds")
        if b is None:
            b = (self.manifest.get("dsm", {}) or {}).get("bounds")
        if not isinstance(b, dict) or not all(k in b for k in ("west", "south", "east", "north")):
            raise RasterError("bounds missing in DOM/DSM manifest")
        return b

    @property
    def west(self) -> float:
        return float(self.bounds["west"])

    @property
    def north(self) -> float:
        return float(self.bounds["north"])

    @property
    def nodata(self) -> float:
        return float((self.manifest.get("dsm", {}) or {}).get("nodata", -9999.0))

    def world(self, col: float, row: float) -> tuple[float, float]:
        """World coordinate of the centre of raster pixel (col, row).

        DOM/DSM bounds are outer edges (width*resolution), while the world
        files use the pixel-centre convention.  Keeping pixel centres here
        avoids a half-pixel systematic shift in every detected feature.
        """
        res = self.resolution
        return (self.west + (float(col) + 0.5) * res,
                self.north - (float(row) + 0.5) * res)


def load_store(dom_dir: str | Path) -> RasterStore:
    """Load the manifest, DOM image, DSM array and valid mask from a map dom output."""
    p = Path(dom_dir).expanduser().resolve()
    manifest_path = p / "manifest.json" if p.is_dir() else p
    if not manifest_path.is_file():
        raise RasterError(f"manifest.json not found: {manifest_path}")
    base = manifest_path.parent
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        raise RasterError(f"cannot read {manifest_path}: {e}") from e
    dom_meta = manifest.get("dom")
    dsm_meta = manifest.get("dsm")
    if not isinstance(dom_meta, dict) or not isinstance(dsm_meta, dict):
        raise RasterError("manifest must contain dom and dsm objects")
    dom_path = base / str(dom_meta.get("file", "dom.png"))
    dsm_path = base / str(dsm_meta.get("file", "dsm.npy"))
    if not dom_path.is_file() or not dsm_path.is_file():
        raise RasterError(f"DOM/DSM files missing under {base}")
    try:
        dom = np.asarray(Image.open(dom_path).convert("RGB"))
        dsm = np.load(dsm_path)
    except Exception as e:  # noqa: BLE001
        raise RasterError(f"cannot load DOM/DSM under {base}: {e}") from e
    if dom.ndim != 3 or dom.shape[2] != 3:
        raise RasterError("DOM must be an RGB image")
    if dsm.ndim != 2 or dom.shape[:2] != dsm.shape:
        raise RasterError(f"DOM/DSM shape mismatch: {dom.shape[:2]} vs {dsm.shape}")
    nodata = float(dsm_meta.get("nodata", -9999.0))
    valid = np.isfinite(dsm) & (dsm != nodata)
    mask_name = dom_meta.get("valid_mask")
    if mask_name:
        mask_path = base / str(mask_name)
        if mask_path.is_file():
            try:
                mask = np.asarray(Image.open(mask_path).convert("L"))
                if mask.shape == valid.shape:
                    valid &= mask > 0
            except Exception:
                pass
    return RasterStore(dom=dom, dsm=dsm.astype(np.float32), valid=valid,
                       manifest=manifest, dom_dir=base)
