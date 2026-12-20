# -*- coding: utf-8 -*-
"""Render georeferenced DOM (RGB orthophoto) and DSM (elevation grid).

Input is a ContextCapture Production_3-style mesh tree (Data/Tile_*/ *.obj,
*.mtl, textures).  The renderer is an offline bridging step: CASS3D's native
export can replace it later without changing the map pipeline contracts.
"""
from __future__ import annotations

import json
import math
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

NODATA = -9999.0
SCHEMA_VERSION = 1


class DomError(ValueError):
    """Raised when a DOM/DSM render cannot be produced."""


def _parse_range(value: Any) -> set[int] | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple, set)):
        return {int(v) for v in value}
    out: set[int] = set()
    for part in str(value).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    return out


def _parse_bbox(value: Any) -> tuple[float, float, float, float] | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)) and len(value) == 4:
        vals = [float(v) for v in value]
    else:
        vals = [float(v) for v in str(value).split(",")]
    if len(vals) != 4:
        raise DomError("bbox must be xmin,ymin,xmax,ymax")
    xmin, ymin, xmax, ymax = vals
    if xmax <= xmin or ymax <= ymin:
        raise DomError("bbox must satisfy xmax > xmin and ymax > ymin")
    return xmin, ymin, xmax, ymax


def _tile_rc(name: str) -> tuple[int, int] | None:
    parts = name.split("_")
    if len(parts) < 3:
        return None
    try:
        return int(parts[1]), int(parts[2])
    except ValueError:
        return None


def _has_tiles(path: Path) -> bool:
    if not path.is_dir():
        return False
    try:
        return any(d.is_dir() and _tile_rc(d.name) for d in path.iterdir())
    except OSError:
        return False


def _resolve_model(model: str | Path) -> tuple[Path, Path]:
    p = Path(model).expanduser().resolve()
    if not p.exists():
        raise DomError(f"model path not found: {p}")
    if p.is_file():
        p = p.parent
    if (p / "Data").is_dir() and _has_tiles(p / "Data"):
        return p, p / "Data"
    if _has_tiles(p):
        parent = p.parent if (p.parent / "metadata.xml").is_file() else p
        return parent, p
    raise DomError("Production_3 Data directory with Tile_* OBJ folders not found")


def _parse_metadata(production_root: Path) -> tuple[list[float], str | None]:
    meta = production_root / "metadata.xml"
    if not meta.is_file():
        raise DomError(f"metadata.xml not found: {meta}")
    origin: list[float] | None = None
    srs: str | None = None
    try:
        for elem in ET.parse(meta).iter():
            tag = elem.tag.split("}")[-1]
            text = (elem.text or "").strip()
            if tag == "SRS" and text:
                srs = text
            elif tag == "SRSOrigin" and text:
                vals = [float(v) for v in text.split(",")]
                if len(vals) not in (2, 3):
                    raise ValueError("SRSOrigin must have 2 or 3 values")
                origin = vals + ([0.0] if len(vals) == 2 else [])
    except Exception as e:  # noqa: BLE001
        raise DomError(f"cannot parse {meta}: {e}") from e
    if origin is None:
        raise DomError(f"SRSOrigin not found in {meta}")
    return origin, srs


def _parse_mtl(path: Path) -> dict[str, dict]:
    mats: dict[str, dict] = {}
    cur: str | None = None
    if not path.is_file():
        return mats
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        q = line.strip().split(None, 1)
        if not q:
            continue
        key = q[0]
        arg = q[1].strip() if len(q) > 1 else ""
        if key == "newmtl":
            cur = arg
            mats[cur] = {"texture": None, "kd": (180, 180, 180)}
        elif cur is None:
            continue
        elif key == "map_Kd" and arg:
            mats[cur]["texture"] = str((path.parent / arg).resolve())
        elif key == "Kd":
            try:
                vals = [max(0, min(255, int(float(v) * 255))) for v in arg.split()[:3]]
                if len(vals) == 3:
                    mats[cur]["kd"] = tuple(vals)
            except ValueError:
                pass
    return mats


def _parse_obj(path: Path):
    verts: list[tuple[float, float, float]] = []
    vts: list[tuple[float, float]] = []
    faces: list[tuple[str, tuple[int, int | None], tuple[int, int | None], tuple[int, int | None]]] = []
    mats: dict[str, dict] = {}
    cur: str | None = None
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("v "):
            q = line.split()
            verts.append((float(q[1]), float(q[2]), float(q[3])))
        elif line.startswith("vt "):
            q = line.split()
            vts.append((float(q[1]), float(q[2])))
        elif line.startswith("usemtl "):
            cur = line[7:].strip()
        elif line.startswith("mtllib "):
            mats.update(_parse_mtl(path.parent / line[7:].strip()))
        elif line.startswith("f "):
            items: list[tuple[int, int | None]] = []
            for tok in line.split()[1:]:
                bits = tok.split("/")
                vi = int(bits[0])
                ti = int(bits[1]) if len(bits) > 1 and bits[1] else None
                if vi < 0:
                    vi = len(verts) + vi
                else:
                    vi -= 1
                if ti is not None:
                    ti = (len(vts) + ti) if ti < 0 else ti - 1
                items.append((vi, ti))
            for i in range(1, len(items) - 1):
                faces.append((cur or "", items[0], items[i], items[i + 1]))
    return verts, vts, faces, mats


def _rgb(color) -> tuple[int, int, int]:
    return tuple(int(c) for c in color[:3])


def _sample_color(tex_path: str | None, uvs, kd, cache: dict[str, Image.Image | None]):
    if not tex_path or uvs is None:
        return _rgb(kd)
    im = cache.get(tex_path)
    if im is None and tex_path not in cache:
        try:
            im = Image.open(tex_path).convert("RGB")
        except Exception:  # noqa: BLE001
            im = None
        cache[tex_path] = im
    if im is None or any(uv is None for uv in uvs):
        return _rgb(kd)
    try:
        u = sum(float(uv[0]) for uv in uvs) / 3.0
        v = sum(float(uv[1]) for uv in uvs) / 3.0
        px = int((u - math.floor(u)) * (im.width - 1))
        py = int((1.0 - (v - math.floor(v))) * (im.height - 1))
        return _rgb(im.getpixel((
            max(0, min(im.width - 1, px)),
            max(0, min(im.height - 1, py)),
        )))
    except Exception:  # noqa: BLE001
        return _rgb(kd)


def _write_world(path: Path, resolution: float, west: float, north: float) -> None:
    content = "\n".join([
        f"{resolution:.12f}",
        "0",
        "0",
        f"{-resolution:.12f}",
        f"{west + resolution / 2.0:.12f}",
        f"{north - resolution / 2.0:.12f}",
    ]) + "\n"
    path.write_text(content, encoding="ascii", newline="\n")


def _height_preview(arr: np.ndarray, valid: np.ndarray, zmin: float, zmax: float) -> Image.Image:
    stops = np.array([
        [0, 0, 128], [0, 128, 255], [0, 200, 90],
        [255, 220, 0], [220, 30, 30],
    ], dtype=float)
    pos = np.linspace(0.0, 1.0, len(stops))
    if zmax <= zmin:
        t = np.zeros_like(arr, dtype=float)
    else:
        t = np.clip((arr - zmin) / (zmax - zmin), 0.0, 1.0)
    rgb = np.empty((arr.shape[0], arr.shape[1], 3), dtype=np.uint8)
    for ch in range(3):
        rgb[:, :, ch] = np.interp(t, pos, stops[:, ch]).astype(np.uint8)
    rgb[~valid] = (255, 255, 255)
    return Image.fromarray(rgb, mode="RGB")


def _paste_texture(dom: Image.Image, timg: Image.Image, pts, uvs) -> bool:
    x0 = max(0, int(math.floor(min(p[0] for p in pts))) - 1)
    y0 = max(0, int(math.floor(min(p[1] for p in pts))) - 1)
    x1 = min(dom.width - 1, int(math.ceil(max(p[0] for p in pts))) + 1)
    y1 = min(dom.height - 1, int(math.ceil(max(p[1] for p in pts))) + 1)
    if x1 < x0 or y1 < y0:
        return False
    bw, bh = x1 - x0 + 1, y1 - y0 + 1
    if bw <= 0 or bh <= 0 or bw * bh > 4_000_000:
        return False
    try:
        mat = []
        rhs = []
        for (px, py), (u, v) in zip(pts, uvs):
            mat.append([px - x0, py - y0, 1.0])
            rhs.append([u * (timg.width - 1), (1.0 - v) * (timg.height - 1)])
        A = np.array(mat, dtype=float)
        B = np.array(rhs, dtype=float)
        e1x, e1y = A[1, 0] - A[0, 0], A[1, 1] - A[0, 1]
        e2x, e2y = A[2, 0] - A[0, 0], A[2, 1] - A[0, 1]
        if abs(e1x * e2y - e1y * e2x) < 1e-9:
            return False
        sol = np.linalg.solve(A, B)
        coeff = (sol[0, 0], sol[1, 0], sol[2, 0], sol[0, 1], sol[1, 1], sol[2, 1])
        patch = timg.transform((bw, bh), Image.AFFINE, coeff, resample=Image.BILINEAR)
        mask = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(mask).polygon([(p[0] - x0, p[1] - y0) for p in pts], fill=255)
        dom.paste(patch, (x0, y0), mask)
        return True
    except Exception:  # noqa: BLE001
        return False


def export_dom(model: str | Path, out_dir: str | Path, *,
               resolution: float = 0.2,
               cols: Any = None, rows: Any = None, bbox: Any = None,
               normal_min: float = 0.15,
               texture_mode: str = "centroid",
               max_pixels: int = 25_000_000,
               max_triangles: int = 3_000_000) -> dict:
    """Render DOM + DSM from a Production_3 mesh tree and write georeferenced files."""
    started = time.perf_counter()
    if resolution <= 0:
        raise DomError("resolution must be > 0")
    if not (0 <= normal_min <= 1):
        raise DomError("normal-min must be between 0 and 1")
    if texture_mode not in ("centroid", "true"):
        raise DomError("texture-mode must be centroid or true")
    if max_pixels <= 0 or max_triangles <= 0:
        raise DomError("max-pixels and max-triangles must be positive")

    production, data_dir = _resolve_model(model)
    origin, srs = _parse_metadata(production)
    colset, rowset = _parse_range(cols), _parse_range(rows)
    tile_dirs = []
    for d in sorted(data_dir.iterdir()):
        rc = _tile_rc(d.name) if d.is_dir() else None
        if not rc:
            continue
        if colset is not None and rc[0] not in colset:
            continue
        if rowset is not None and rc[1] not in rowset:
            continue
        tile_dirs.append(d)
    if not tile_dirs:
        raise DomError("no matching tile directories")

    bbox_abs = _parse_bbox(bbox)
    if bbox_abs:
        bbox_local = (bbox_abs[0] - origin[0], bbox_abs[1] - origin[1],
                      bbox_abs[2] - origin[0], bbox_abs[3] - origin[1])
    else:
        bbox_local = None

    src_min = [float("inf")] * 3
    src_max = [float("-inf")] * 3
    tris = []
    tex_cache: dict[str, Image.Image | None] = {}
    tiles_with_triangles = 0

    for tile in tile_dirs:
        before = len(tris)
        for obj in sorted(tile.glob("*.obj")):
            verts, vts, faces, mats = _parse_obj(obj)
            if not verts or not faces:
                continue
            for x, y, z in verts:
                if x < src_min[0]: src_min[0] = x
                if y < src_min[1]: src_min[1] = y
                if z < src_min[2]: src_min[2] = z
                if x > src_max[0]: src_max[0] = x
                if y > src_max[1]: src_max[1] = y
                if z > src_max[2]: src_max[2] = z
            for matname, a, b, c in faces:
                pa, pb, pc = verts[a[0]], verts[b[0]], verts[c[0]]
                if bbox_local:
                    if (max(pa[0], pb[0], pc[0]) < bbox_local[0]
                            or min(pa[0], pb[0], pc[0]) > bbox_local[2]
                            or max(pa[1], pb[1], pc[1]) < bbox_local[1]
                            or min(pa[1], pb[1], pc[1]) > bbox_local[3]):
                        continue
                ux, uy, uz = pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2]
                vx, vy, vz = pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2]
                nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
                ln = math.sqrt(nx * nx + ny * ny + nz * nz)
                if ln <= 1e-12 or abs(nz) / ln < normal_min:
                    continue
                mat = mats.get(matname) or {}
                tex = mat.get("texture")
                kd = mat.get("kd") or (180, 180, 180)
                uvs = None
                if tex and a[1] is not None and b[1] is not None and c[1] is not None:
                    uvs = (vts[a[1]], vts[b[1]], vts[c[1]])
                color = _sample_color(tex, uvs, kd, tex_cache)
                if texture_mode == "true" and tex and uvs:
                    tris.append(((pa[2] + pb[2] + pc[2]) / 3.0, (pa, pb, pc),
                                 color, tex, uvs))
                else:
                    tris.append(((pa[2] + pb[2] + pc[2]) / 3.0, (pa, pb, pc),
                                 color, None, None))
                if len(tris) > max_triangles:
                    raise DomError(f"triangle cap exceeded: > {max_triangles}")
        if len(tris) > before:
            tiles_with_triangles += 1

    if not tris:
        raise DomError("no upward-facing triangles sampled in the requested area")
    if bbox_abs:
        lx0, ly0, lx1, ly1 = bbox_local
    else:
        if not all(math.isfinite(v) for v in src_min + src_max):
            raise DomError("could not determine source bounds")
        lx0, ly0, lx1, ly1 = src_min[0], src_min[1], src_max[0], src_max[1]

    width = max(1, int(math.ceil((lx1 - lx0) / resolution)) + 1)
    height = max(1, int(math.ceil((ly1 - ly0) / resolution)) + 1)
    if width * height > max_pixels:
        raise DomError(f"raster would be {width}x{height} pixels; increase resolution/crop or max-pixels")
    west, north = lx0 + origin[0], ly1 + origin[1]
    east, south = west + width * resolution, north - height * resolution
    out = Path(out_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)

    tris.sort(key=lambda t: t[0])
    dom = Image.new("RGB", (width, height), (250, 250, 250))
    dsm_img = Image.new("F", (width, height), NODATA)
    draw_dom = ImageDraw.Draw(dom)
    draw_dsm = ImageDraw.Draw(dsm_img)

    for avgz, (pa, pb, pc), color, tex_path, uvs in tris:
        pts = [((p[0] - lx0) / resolution, (ly1 - p[1]) / resolution) for p in (pa, pb, pc)]
        draw_dsm.polygon(pts, fill=float(avgz + origin[2]))
        if tex_path and uvs:
            timg = tex_cache.get(tex_path)
            if timg is None and tex_path not in tex_cache:
                try:
                    timg = Image.open(tex_path).convert("RGB")
                except Exception:  # noqa: BLE001
                    timg = None
                tex_cache[tex_path] = timg
            if timg is not None and _paste_texture(dom, timg, pts, uvs):
                continue
        draw_dom.polygon(pts, fill=color)

    dom_path = out / "dom.png"
    dom.save(dom_path)
    arr = np.asarray(dsm_img, dtype=np.float32)
    valid = np.isfinite(arr) & (arr != NODATA)
    if not valid.any():
        raise DomError("DSM contains no valid pixels")
    valid_mask = (valid.astype(np.uint8) * 255)
    Image.fromarray(valid_mask, mode="L").save(out / "dom_valid.png")
    np.save(out / "dsm.npy", arr)
    zmin = float(arr[valid].min())
    zmax = float(arr[valid].max())
    zmean = float(arr[valid].mean())
    preview = _height_preview(arr, valid, zmin, zmax)
    preview.save(out / "dsm_preview.png")
    _write_world(out / "dom.pgw", resolution, west, north)
    _write_world(out / "dsm.pgw", resolution, west, north)

    source = {
        "production_root": str(production),
        "data_dir": str(data_dir),
        "srs": srs,
        "origin": origin,
        "tiles_selected": len(tile_dirs),
        "tile_names": [d.name for d in tile_dirs],
        "tiles_with_triangles": tiles_with_triangles,
        "triangles": len(tris),
        "requested_bbox": list(bbox_abs) if bbox_abs else None,
    }
    dom_meta = {
        "schema_version": SCHEMA_VERSION,
        "type": "dom",
        "file": "dom.png",
        "valid_mask": "dom_valid.png",
        "world_file": "dom.pgw",
        "width": width,
        "height": height,
        "resolution_m": resolution,
        "bounds": {"west": west, "south": south, "east": east, "north": north},
        "origin": origin,
        "srs": srs,
        "texture_mode": texture_mode,
        "normal_min": normal_min,
        "source": source,
    }
    dsm_meta = {
        "schema_version": SCHEMA_VERSION,
        "type": "dsm",
        "file": "dsm.npy",
        "preview": "dsm_preview.png",
        "world_file": "dsm.pgw",
        "width": width,
        "height": height,
        "resolution_m": resolution,
        "bounds": {"west": west, "south": south, "east": east, "north": north},
        "origin": origin,
        "srs": srs,
        "nodata": NODATA,
        "unit": "metre",
        "elevation_min": zmin,
        "elevation_max": zmax,
        "elevation_mean": zmean,
        "valid_pixels": int(valid.sum()),
        "source": source,
    }
    (out / "dom.json").write_text(json.dumps(dom_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "dsm.json").write_text(json.dumps(dsm_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    result = {
        "ok": True,
        "out_dir": str(out),
        "source": source,
        "dom": dom_meta,
        "dsm": dsm_meta,
        "seconds": round(time.perf_counter() - started, 3),
    }
    (out / "manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
