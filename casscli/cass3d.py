# -*- coding: utf-8 -*-
"""CASS3D native bridge.

This module connects to a running CASS/AutoCAD process, loads CASS3D models
and answers height queries over a small localhost-only JSON protocol. No panel
clicks or mouse input are used.

Typical use:

    casscli cass3d start
    casscli cass3d open --path "C:/path/to/Production_2/metadata.xml"
    casscli cass3d get-z --xy 500000,3000000 --xy 500010,3000010
    casscli cass3d stop

The long-lived daemon is an implementation detail; state is stored under
runtime_dir()/cass3d_bridge.json.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import secrets
from collections import defaultdict
import socket
import subprocess
import sys
import time
import traceback
from pathlib import Path

from .util import CliError, acad_processes, acad_windows, fail, ok, runtime_dir

STATE_NAME = "cass3d_bridge.json"
LOG_NAME = "cass3d_bridge.log"
DEFAULT_TIMEOUT = 150.0


def _state_path() -> Path:
    return runtime_dir() / STATE_NAME


def _log_path() -> Path:
    return runtime_dir() / LOG_NAME


def _read_state() -> dict | None:
    p = _state_path()
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def parse_points(xy_values, file_path: str | None = None) -> list[list[float]]:
    """Parse repeated --xy values and/or a JSON file into [[x, y], ...]."""
    points: list[list[float]] = []
    for raw in xy_values or []:
        for chunk in str(raw).replace(";", " ").split():
            parts = [p.strip() for p in chunk.split(",") if p.strip()]
            if len(parts) != 2:
                raise CliError(f"invalid point: {chunk!r} (expected x,y)")
            try:
                points.append([float(parts[0]), float(parts[1])])
            except ValueError as e:
                raise CliError(f"invalid point: {chunk!r}: {e}") from e
    if file_path:
        try:
            obj = json.loads(Path(file_path).read_text(encoding="utf-8-sig"))
        except Exception as e:  # noqa: BLE001
            raise CliError(f"cannot read points file: {file_path}: {e}") from e
        if not isinstance(obj, list):
            raise CliError("points file must contain a JSON list")
        for i, item in enumerate(obj):
            try:
                if isinstance(item, dict):
                    x, y = item["x"], item["y"]
                else:
                    x, y = item[0], item[1]
                points.append([float(x), float(y)])
            except Exception as e:  # noqa: BLE001
                raise CliError(f"bad point at index {i}: {item!r}: {e}") from e
    if not points:
        raise CliError("no points supplied; use --xy X,Y or --file points.json")
    return points


def _remove_state(expect_pid: int | None = None) -> None:
    p = _state_path()
    try:
        if expect_pid is not None:
            st = _read_state()
            if st and int(st.get("daemon_pid", -1)) != expect_pid:
                return
        p.unlink(missing_ok=True)
    except Exception:
        pass


def _request(state: dict, payload: dict, timeout: float = 60.0) -> dict:
    body = dict(payload)
    body["token"] = state.get("token")
    raw = (json.dumps(body, ensure_ascii=False) + "\n").encode("utf-8")
    s = socket.create_connection(("127.0.0.1", int(state["port"])), timeout=timeout)
    try:
        s.settimeout(timeout)
        s.sendall(raw)
        buf = bytearray()
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
            if b"\n" in buf:
                break
        if not buf:
            raise OSError("empty bridge response")
        return json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
    finally:
        with contextlib.suppress(Exception):
            s.close()


def _ping(state: dict | None) -> dict | None:
    if not state:
        return None
    try:
        resp = _request(state, {"cmd": "ping"}, timeout=10.0)
    except Exception:
        return None
    return resp if resp.get("ok") else None


def _find_main_window() -> dict | None:
    wins = acad_windows()
    candidates = []
    for w in wins:
        title = str(w.get("title") or "")
        up = title.strip().upper()
        if up == "CASS3D":
            continue
        if "CASS" in up:
            candidates.append(w)
    # Prefer the drawing frame, typically "南方CASS10 - [Drawing1.dwg]".
    for w in candidates:
        if "[" in str(w.get("title") or ""):
            return w
    if candidates:
        return candidates[0]
    return wins[0] if wins else None


def _ensure_cass(timeout: float = DEFAULT_TIMEOUT) -> dict | None:
    """Return None on success, otherwise a failure payload."""
    if _find_main_window():
        return None
    from . import session  # import lazily to avoid import cycles

    res = session.ensure(timeout=timeout)
    if not res.get("ok"):
        return res
    deadline = time.time() + 20.0
    while time.time() < deadline:
        if _find_main_window():
            return None
        time.sleep(0.5)
    return fail("CASS main window not found after session.ensure")


def _start_daemon(cass_pid: int, hwnd: int, timeout: float) -> dict:
    state_path = _state_path()
    with contextlib.suppress(FileNotFoundError):
        state_path.unlink()
    pkg_root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(pkg_root) + os.pathsep + env.get("PYTHONPATH", "")
    log_path = _log_path()
    logf = open(log_path, "ab")
    cmd = [
        sys.executable, "-m", "casscli.cass3d",
        "--serve", "--pid", str(cass_pid), "--hwnd", str(hwnd),
        "--state", str(state_path),
    ]
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(pkg_root), env=env, stdin=subprocess.DEVNULL,
            stdout=logf, stderr=logf, close_fds=True, creationflags=flags,
        )
    except Exception as e:  # noqa: BLE001
        logf.close()
        return fail(f"failed to spawn CASS3D bridge: {type(e).__name__}: {e}")
    finally:
        with contextlib.suppress(Exception):
            logf.close()
    deadline = time.time() + min(max(timeout, 15.0), 60.0)
    while time.time() < deadline:
        st = _read_state()
        if st:
            ping = _ping(st)
            if ping:
                return ok({
                    "started": True,
                    "already_running": False,
                    "cass_pid": cass_pid,
                    "daemon_pid": st.get("daemon_pid"),
                    "hwnd": hwnd,
                    "port": st.get("port"),
                    "log": str(log_path),
                    "model_open": ping.get("model_open", False),
                    "model": ping.get("model", ""),
                    "attached": ping.get("attached", False),
                })
        if proc.poll() is not None:
            break
        time.sleep(0.25)
    # Leave the log for diagnosis; clean a stale state file.
    _remove_state()
    tail = ""
    with contextlib.suppress(Exception):
        tail = log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
    return fail("CASS3D bridge did not become ready", log=str(log_path), log_tail=tail)


def start(timeout: float = DEFAULT_TIMEOUT, start_cass: bool = True) -> dict:
    st = _read_state()
    ping = _ping(st)
    if ping and st:
        pid = int(st.get("cass_pid", -1))
        if pid in set(acad_processes()):
            return ok({
                "running": True,
                "already_running": True,
                "cass_pid": pid,
                "daemon_pid": st.get("daemon_pid"),
                "hwnd": st.get("hwnd"),
                "port": st.get("port"),
                "model_open": ping.get("model_open", False),
                "model": ping.get("model", ""),
                "attached": ping.get("attached", False),
            })
        stop()
    if start_cass:
        err = _ensure_cass(timeout=timeout)
        if err:
            return err
    win = _find_main_window()
    if not win:
        return fail("CASS main window not found; start CASS first")
    return _start_daemon(int(win["pid"]), int(win["hwnd"]), timeout=timeout)


def status() -> dict:
    st = _read_state()
    ping = _ping(st)
    if ping and st:
        return ok({
            "running": True,
            "cass_pid": st.get("cass_pid"),
            "daemon_pid": st.get("daemon_pid"),
            "hwnd": st.get("hwnd"),
            "port": st.get("port"),
            "model_open": ping.get("model_open", False),
            "model": ping.get("model", ""),
            "viewer_hwnd": ping.get("viewer_hwnd", "0"),
            "attached": ping.get("attached", False),
        })
    if st:
        _remove_state()
        return ok({"running": False, "stale": True})
    return ok({"running": False})


def stop() -> dict:
    st = _read_state()
    if not st:
        return ok({"running": False, "stopped": False})
    resp = None
    with contextlib.suppress(Exception):
        resp = _request(st, {"cmd": "shutdown"}, timeout=30.0)
    _remove_state()
    return ok({"running": False, "stopped": bool(resp and resp.get("ok"))})


def _ensure_bridge() -> tuple[dict | None, dict | None]:
    st = _read_state()
    ping = _ping(st)
    if ping and st:
        return st, ping
    res = start(timeout=DEFAULT_TIMEOUT, start_cass=True)
    if not res.get("ok"):
        return None, res
    st = _read_state()
    ping = _ping(st)
    if not ping:
        return None, fail("CASS3D bridge state disappeared")
    return st, ping


def attach_existing(index: int | None = None, context: str | None = None,
                    vtable_rva: int | None = None) -> dict:
    """Attach the bridge to the model object owned by the CASS3D UI window.

    ``vtable_rva`` overrides the context table offset recorded for the current
    CASS3D build, for machines running a different build.
    """
    st = _read_state()
    ping = _ping(st)
    if ping and st:
        reuse = False
        if ping.get("attached"):
            if index is None and context is None and vtable_rva is None:
                reuse = True
            elif context and ping.get("context") and str(context).lower() == str(ping["context"]).lower():
                reuse = True
        if reuse:
            return ok({
                "running": True, "attached": True, "already_attached": True,
                "context": ping.get("context"),
                "cass_pid": st.get("cass_pid"),
                "daemon_pid": st.get("daemon_pid"),
                "model": ping.get("model", ""),
            })
        # Switch modes (or re-scan for a different UI instance) cleanly.
        stop()
    if not acad_processes():
        return fail("CASS is not running; open the model in the CASS3D panel first")
    win = _find_main_window()
    if not win:
        return fail("CASS main window not found; load the model in the CASS3D panel first")
    res = _start_daemon(int(win["pid"]), int(win["hwnd"]), timeout=60.0)
    if not res.get("ok"):
        return res
    st2 = _read_state()
    if not st2:
        return fail("CASS3D bridge state disappeared")
    payload = {"cmd": "attach_existing"}
    if index is not None:
        payload["index"] = int(index)
    if context is not None:
        payload["context"] = str(context)
    if vtable_rva is not None:
        payload["vtable_rva"] = int(vtable_rva)
    try:
        resp = _request(st2, payload, timeout=300.0)
    except Exception as e:  # noqa: BLE001
        return fail(f"CASS3D attach request failed: {type(e).__name__}: {e}")
    if not resp.get("ok"):
        return resp
    out = {
        "attached": True,
        "context": resp.get("context"),
        "object": resp.get("object"),
        "vtable": resp.get("vtable"),
        "selected_index": resp.get("selected_index"),
        "candidate_count": resp.get("candidate_count"),
        "cass_pid": st2.get("cass_pid"),
        "daemon_pid": st2.get("daemon_pid"),
        "model": "(CASS3D UI attached)",
    }
    if "candidates" in resp:
        out["candidates"] = resp.get("candidates")
    return ok(out)


def open_model(path: str, wait: float | None = None) -> dict:
    model = Path(path).expanduser().resolve()
    if not model.exists():
        return fail(f"model path not found: {model}")
    st, ping = _ensure_bridge()
    if ping is None:
        return st or fail("CASS3D bridge not available")
    if not ping.get("module_loaded", True):
        return fail("Cass3D.dll not loaded in the active CASS process",
                    bridge_hint="CASS3D is auto-loaded by acad.rx; start CASS after installing CASS3D")
    if ping.get("attached"):
        return fail("bridge is attached to the CASS3D UI instance; use get-z/profile/contour/line3d, "
                    "or run 'cass3d stop' before opening a managed model")
    try:
        resp = _request(st, {"cmd": "open_model", "path": str(model)}, timeout=300.0)
    except Exception as e:  # noqa: BLE001
        return fail(f"CASS3D open_model request failed: {type(e).__name__}: {e}")
    if not resp.get("ok"):
        return resp
    if wait is None:
        # CASS3D loads ContextCapture productions asynchronously after openModel.
        wait = 20.0 if model.suffix.lower() == ".xml" else 0.0
    if wait and wait > 0:
        time.sleep(wait)
    return ok({
        "path": str(model),
        "open_model": resp.get("open_model"),
        "model_open": resp.get("model_open"),
        "viewer_hwnd": resp.get("viewer_hwnd"),
        "cass_pid": st.get("cass_pid"),
        "daemon_pid": st.get("daemon_pid"),
    })


def close_model() -> dict:
    st, ping = _ensure_bridge()
    if ping is None:
        return st or fail("CASS3D bridge not available")
    try:
        return _request(st, {"cmd": "close_model"}, timeout=60.0)
    except Exception as e:  # noqa: BLE001
        return fail(f"CASS3D close_model request failed: {type(e).__name__}: {e}")


def get_z(points: list[list[float]], chunk_size: int = 50000) -> dict:
    if not points:
        return fail("no points supplied")
    st, ping = _ensure_bridge()
    if ping is None:
        return st or fail("CASS3D bridge not available")
    results: list[dict] = []
    chunks = 0
    step = max(1, int(chunk_size))
    for start in range(0, len(points), step):
        chunk = points[start:start + step]
        try:
            resp = _request(st, {"cmd": "get_z_batch", "points": chunk}, timeout=180.0)
        except Exception as e:  # noqa: BLE001
            return fail(f"CASS3D get_z request failed: {type(e).__name__}: {e}")
        if not resp.get("ok"):
            return resp
        results.extend(resp.get("points") or [])
        chunks += 1
    return ok({"points": results, "count": len(results), "chunks": chunks})


# ---------------------------------------------------------------------------
# model-derived geometry helpers
# ---------------------------------------------------------------------------

def _lstr(s: str) -> str:
    return '"' + str(s).replace("\\", "/").replace('"', '\\"') + '"'


def _num(v: float) -> str:
    return f"{float(v):.10g}"


def _sample_path(points, step: float, closed: bool, max_points: int):
    pts = [(float(p[0]), float(p[1])) for p in points]
    if len(pts) < 2:
        raise CliError("path needs at least two x,y points")
    if step < 0:
        raise CliError("step must be >= 0")
    if max_points is not None and max_points <= 0:
        raise CliError("max-points must be positive")
    segments = list(zip(pts, pts[1:]))
    if closed:
        segments.append((pts[-1], pts[0]))
    samples = [[pts[0][0], pts[0][1], 0.0]]
    total = 0.0
    for (x0, y0), (x1, y1) in segments:
        length = math.hypot(x1 - x0, y1 - y0)
        if length <= 1e-12:
            continue
        n = 1 if step <= 0 else max(1, int(math.ceil(length / step - 1e-12)))
        if max_points is not None and len(samples) + n > max_points:
            raise CliError(
                f"path sampling would exceed max-points={max_points}; "
                "increase --step or --max-points"
            )
        for k in range(1, n + 1):
            t = k / n
            samples.append([x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, total + length * t])
        total += length
    if len(samples) < 2:
        raise CliError("path has no non-zero-length segments")
    return samples, total


def _z_for_samples(samples):
    zr = get_z([[s[0], s[1]] for s in samples])
    if not zr.get("ok"):
        return None, zr
    zlist = zr.get("points") or []
    if len(zlist) != len(samples):
        return None, fail(
            "bridge returned a different point count",
            expected=len(samples), got=len(zlist),
        )
    return zlist, None


def _draw_3d_polyline(points_xyz, layer: str, closed: bool = False, timeout: float = 120.0) -> dict:
    from . import entities

    pts = [[float(p[0]), float(p[1]), float(p[2])] for p in points_xyz]
    if len(pts) < 2:
        return fail("3D polyline needs at least two vertices")
    layer_lit = _lstr(layer)
    p_lisp = " ".join(
        f"(list {_num(x)} {_num(y)} {_num(z)})" for x, y, z in pts
    )
    body = (
        f"(if (not (tblsearch \"LAYER\" {layer_lit})) (command \"_.-LAYER\" \"_N\" {layer_lit} \"\"))\n"
        f"(setq ccl-pts (list {p_lisp}))\n"
        f"(setq ccl-closed {'T' if closed else 'nil'})\n"
        "(command \"_.3DPOLY\")\n"
        "(foreach ccl-p ccl-pts (command ccl-p))\n"
        "(command \"\")\n"
        "(setq ccl-hdr (entlast))\n"
        "(setq ccl-ok (if (and ccl-hdr (= (cdr (assoc 0 (entget ccl-hdr))) \"POLYLINE\")) T nil))\n"
        "(if ccl-ok\n"
        "  (progn\n"
        "    (setq ccl-ed (entget ccl-hdr))\n"
        f"    (if (assoc 8 ccl-ed) (setq ccl-ed (subst (cons 8 {layer_lit}) (assoc 8 ccl-ed) ccl-ed)))\n"
        "    (entmod ccl-ed)\n"
        "    (if ccl-closed (progn (setq ccl-ed (if (assoc 70 ccl-ed) (subst (cons 70 9) (assoc 70 ccl-ed) ccl-ed) (append ccl-ed (list (cons 70 9))))) (entmod ccl-ed)))\n"
        "    (list T (cdr (assoc 5 ccl-ed)) (itoa (length ccl-pts)))\n"
        "  )\n"
        "  (list nil \"3DPOLY command failed\")\n"
        ")\n"
    )
    return entities._run("cass3d-3dpoly", body, ["handle", "vertices"], timeout=timeout)


def _draw_contour_polylines(contours, layer: str, timeout: float = 180.0) -> dict:
    from . import entities

    items = []
    for item in contours:
        level = float(item["level"])
        for poly in item.get("polylines") or []:
            if len(poly) < 2:
                continue
            p_lisp = " ".join(
                f"(list {_num(p[0])} {_num(p[1])} {_num(level)})" for p in poly
            )
            items.append(f"(list {p_lisp})")
    if not items:
        return ok({"count": 0})
    layer_lit = _lstr(layer)
    body = (
        f"(if (not (tblsearch \"LAYER\" {layer_lit})) (command \"_.-LAYER\" \"_N\" {layer_lit} \"\"))\n"
        f"(setq ccl-items (list {' '.join(items)}))\n"
        "(setq ccl-count 0)\n"
        "(foreach ccl-it ccl-items\n"
        "  (setq ccl-poly ccl-it)\n"
        "  (command \"_.3DPOLY\")\n"
        "  (foreach ccl-p ccl-poly (command ccl-p))\n"
        "  (command \"\")\n"
        "  (setq ccl-e (entlast))\n"
        "  (if (and ccl-e (= (cdr (assoc 0 (entget ccl-e))) \"POLYLINE\"))\n"
        "    (progn\n"
        "      (setq ccl-ed (entget ccl-e))\n"
        f"      (if (assoc 8 ccl-ed) (setq ccl-ed (subst (cons 8 {layer_lit}) (assoc 8 ccl-ed) ccl-ed)))\n"
        "      (entmod ccl-ed)\n"
        "      (setq ccl-count (1+ ccl-count))\n"
        "    )\n"
        "  )\n"
        ")\n"
        "(list T ccl-count)\n"
    )
    return entities._run("cass3d-contour", body, ["count"], timeout=timeout)


_CASS_CONTOUR_CODES = {"first": "201101", "index": "201102", "intermediate": "201103"}


def _cass_contour_specs() -> dict:
    defaults = {
        "first": {"code": "201101", "layer": "DGX", "linetype": "continuous",
                  "width": 0.15, "name": "等高线首曲线"},
        "index": {"code": "201102", "layer": "DGX", "linetype": "continuous",
                  "width": 0.3, "name": "等高线计曲线"},
        "intermediate": {"code": "201103", "layer": "DGX", "linetype": "x12",
                         "width": 0.15, "name": "等高线间曲线"},
    }
    try:
        from . import entities
        features = entities.load_features()
    except Exception:
        return defaults
    by_code = {str(it.get("code")): it for it in features}
    for kind, spec in defaults.items():
        item = by_code.get(spec["code"])
        if not item:
            continue
        if item.get("layer"):
            spec["layer"] = str(item["layer"])
        if item.get("symbol"):
            spec["linetype"] = str(item["symbol"])
        if item.get("name"):
            spec["name"] = str(item["name"])
        try:
            if item.get("width") not in (None, ""):
                spec["width"] = float(item["width"])
        except (TypeError, ValueError):
            pass
    return defaults


def _draw_cass_contour_features(contours, specs, timeout: float = 180.0) -> dict:
    from . import entities

    items = []
    for item in contours:
        kind = item.get("kind") or "first"
        spec = specs.get(kind) or specs["first"]
        level = float(item["level"])
        for poly in item.get("polylines") or []:
            if len(poly) < 2:
                continue
            pts = " ".join(f"(list {_num(p[0])} {_num(p[1])})" for p in poly)
            items.append(
                f"(list {_lstr(spec['code'])} {_lstr(spec['layer'])} "
                f"{_lstr(spec['linetype'])} {_num(spec['width'])} {_num(level)} "
                f"(list {pts}))"
            )
    if not items:
        return ok({"count": 0})
    body = (
        "(if (not (tblsearch \"APPID\" \"SOUTH\")) (regapp \"SOUTH\"))\n"
        f"(setq ccl-items (list {' '.join(items)}))\n"
        "(setq ccl-count 0)\n"
        "(foreach ccl-it ccl-items\n"
        "  (setq ccl-code (nth 0 ccl-it) ccl-layer (nth 1 ccl-it) ccl-lt (nth 2 ccl-it) "
        "ccl-wx (nth 3 ccl-it) ccl-elev (nth 4 ccl-it) ccl-poly (nth 5 ccl-it))\n"
        "  (if (not (tblsearch \"LAYER\" ccl-layer)) (command \"_.-LAYER\" \"_N\" ccl-layer \"\"))\n"
        "  (if (not (tblsearch \"LTYPE\" ccl-lt)) (setq ccl-lt \"Continuous\"))\n"
        "  (setq ccl-before (entlast))\n"
        "  (setq ccl-e (entmake (append (list '(0 . \"LWPOLYLINE\") '(100 . \"AcDbEntity\") "
        "(cons 8 ccl-layer) (cons 6 ccl-lt) '(100 . \"AcDbPolyline\") "
        "(cons 90 (length ccl-poly)) '(70 . 0) (cons 43 0.0) (cons 38 ccl-elev)) "
        "(mapcar '(lambda (p) (cons 10 p)) ccl-poly))))\n"
        "  (setq ccl-ent (entlast))\n"
        "  (if (and ccl-e ccl-ent (not (equal ccl-before ccl-ent)))\n"
        "    (progn\n"
        "      (setq ccl-ed (entget ccl-ent))\n"
        "      (setq ccl-ed (append ccl-ed (list (list -3 (list \"SOUTH\" "
        "(cons 1000 ccl-code) (cons 1040 ccl-wx))))))\n"
        "      (entmod ccl-ed)\n"
        "      (setq ccl-count (1+ ccl-count)))\n"
        "  )\n"
        ")\n"
        "(list T ccl-count)\n"
    )
    return entities._run("cass3d-cass-contour", body, ["count"], timeout=timeout)


def _contour_label_anchor(poly):
    if len(poly) < 2:
        return None
    best = None
    for i in range(len(poly) - 1):
        x1, y1 = poly[i]
        x2, y2 = poly[i + 1]
        dx, dy = x2 - x1, y2 - y1
        d2 = dx * dx + dy * dy
        if best is None or d2 > best[0]:
            best = (d2, (x1 + x2) / 2.0, (y1 + y2) / 2.0, math.atan2(dy, dx))
    if best is None:
        return None
    return best[1], best[2], best[3]


def _draw_contour_labels(contours, layer: str, height: float, timeout: float = 180.0) -> dict:
    from . import entities

    items = []
    for item in contours:
        level = float(item["level"])
        label = f"{level:.2f}".rstrip("0").rstrip(".")
        for poly in item.get("polylines") or []:
            anchor = _contour_label_anchor(poly)
            if anchor is None:
                continue
            x, y, angle = anchor
            items.append(f"(list {_lstr(label)} {_num(x)} {_num(y)} {_num(level)} {_num(angle)})")
    if not items:
        return ok({"count": 0})
    layer_lit = _lstr(layer)
    body = (
        f"(if (not (tblsearch \"LAYER\" {layer_lit})) (command \"_.-LAYER\" \"_N\" {layer_lit} \"\"))\n"
        f"(setq ccl-items (list {' '.join(items)}))\n"
        "(setq ccl-count 0)\n"
        "(foreach ccl-it ccl-items\n"
        "  (setq ccl-txt (nth 0 ccl-it) ccl-x (nth 1 ccl-it) ccl-y (nth 2 ccl-it) "
        "ccl-z (nth 3 ccl-it) ccl-ang (nth 4 ccl-it))\n"
        "  (setq ccl-before (entlast))\n"
        "  (setq ccl-e (entmake (list '(0 . \"TEXT\") '(100 . \"AcDbEntity\") "
        f"(cons 8 {layer_lit}) '(100 . \"AcDbText\") (cons 10 (list ccl-x ccl-y ccl-z)) "
        f"(cons 40 {_num(height)}) (cons 1 ccl-txt) (cons 50 ccl-ang))))\n"
        "  (setq ccl-ent (entlast))\n"
        "  (if (and ccl-e ccl-ent (not (equal ccl-before ccl-ent)))\n"
        "    (setq ccl-count (1+ ccl-count)))\n"
        ")\n"
        "(list T ccl-count)\n"
    )
    return entities._run("cass3d-contour-label", body, ["count"], timeout=timeout)


def profile(path: str, step: float = 1.0, draw: bool = False, layer: str = "CASS3D_PROFILE",
            max_points: int = 200000, timeout: float = 120.0) -> dict:
    try:
        points = parse_points([path])
    except CliError as e:
        return fail(str(e))
    if step <= 0:
        return fail("profile step must be > 0")
    try:
        samples, total = _sample_path(points, step, False, max_points)
    except CliError as e:
        return fail(str(e))
    zlist, zerr = _z_for_samples(samples)
    if zerr:
        return zerr
    out_points = []
    valid_count = 0
    invalid_count = 0
    zvals = []
    for (x, y, station), zr in zip(samples, zlist):
        okz = bool(zr.get("ok"))
        z = zr.get("z") if okz else None
        if okz:
            valid_count += 1
            zvals.append(float(z))
        else:
            invalid_count += 1
        out_points.append({
            "station": round(station, 6), "x": x, "y": y,
            "z": (round(float(z), 6) if okz else None), "ok": okz,
        })
    result = ok({
        "path": str(path),
        "step": step,
        "length": round(total, 6),
        "count": len(samples),
        "valid": valid_count,
        "invalid": invalid_count,
        "z_min": round(min(zvals), 6) if zvals else None,
        "z_max": round(max(zvals), 6) if zvals else None,
        "points": out_points,
    })
    if draw:
        if invalid_count:
            result["draw"] = {
                "ok": False,
                "error": f"{invalid_count} sampled points have no model elevation; profile not drawn",
            }
        else:
            result["draw"] = _draw_3d_polyline(
                [[p["x"], p["y"], p["z"]] for p in out_points],
                layer, closed=False, timeout=timeout,
            )
    return result


def line3d(path: str, step: float = 0.0, closed: bool = False, layer: str = "CASS3D_3DLINE",
           max_points: int = 200000, timeout: float = 120.0) -> dict:
    try:
        points = parse_points([path])
    except CliError as e:
        return fail(str(e))
    try:
        samples, total = _sample_path(points, step, closed, max_points)
    except CliError as e:
        return fail(str(e))
    zlist, zerr = _z_for_samples(samples)
    if zerr:
        return zerr
    triples = []
    invalid = []
    for i, ((x, y, station), zr) in enumerate(zip(samples, zlist)):
        if not zr.get("ok"):
            invalid.append({"index": i, "station": round(station, 6), "x": x, "y": y})
            continue
        triples.append([x, y, float(zr.get("z"))])
    if invalid:
        return fail(f"{len(invalid)} sampled points have no model elevation; 3D polyline not drawn",
                    invalid=invalid[:200], invalid_count=len(invalid))
    if closed and len(triples) > 2:
        first, last = triples[0], triples[-1]
        if abs(first[0] - last[0]) <= 1e-9 and abs(first[1] - last[1]) <= 1e-9:
            triples = triples[:-1]
    if len(triples) < 2:
        return fail("3D polyline needs at least two valid vertices")
    draw = _draw_3d_polyline(triples, layer, closed=closed, timeout=timeout)
    if not draw.get("ok"):
        return draw
    return ok({
        "path": str(path),
        "step": step,
        "length": round(total, 6),
        "vertices": len(triples),
        "closed": closed,
        "handle": draw.get("handle"),
        "layer": layer,
    })


def _parse_window(text: str):
    parts = [p.strip() for p in str(text).replace(";", ",").replace(" ", ",").split(",") if p.strip()]
    if len(parts) != 4:
        raise CliError("window must be x1,y1,x2,y2")
    try:
        x1, y1, x2, y2 = [float(p) for p in parts]
    except ValueError as e:
        raise CliError(f"invalid window: {text!r}: {e}") from e
    if x2 <= x1 or y2 <= y1:
        raise CliError("window must satisfy x2>x1 and y2>y1")
    return x1, y1, x2, y2


def _marching_squares_level(vals, xs, ys, level: float):
    ny = len(vals)
    nx = len(vals[0]) if ny else 0

    def edge_point(xa, ya, za, xb, yb, zb):
        if za == zb:
            return [(xa + xb) * 0.5, (ya + yb) * 0.5]
        t = (level - za) / (zb - za)
        return [xa + (xb - xa) * t, ya + (yb - ya) * t]

    segments = []
    for j in range(ny - 1):
        for i in range(nx - 1):
            z0 = vals[j][i]
            z1 = vals[j][i + 1]
            z2 = vals[j + 1][i + 1]
            z3 = vals[j + 1][i]
            if z0 is None or z1 is None or z2 is None or z3 is None:
                continue
            b0 = z0 >= level
            b1 = z1 >= level
            b2 = z2 >= level
            b3 = z3 >= level
            mask = (1 if b0 else 0) | (2 if b1 else 0) | (4 if b2 else 0) | (8 if b3 else 0)
            if mask in (0, 15):
                continue
            x0, x1 = xs[i], xs[i + 1]
            y0, y1 = ys[j], ys[j + 1]
            e = [None, None, None, None]
            if b0 != b1:
                e[0] = edge_point(x0, y0, z0, x1, y0, z1)
            if b1 != b2:
                e[1] = edge_point(x1, y0, z1, x1, y1, z2)
            if b2 != b3:
                e[2] = edge_point(x1, y1, z2, x0, y1, z3)
            if b3 != b0:
                e[3] = edge_point(x0, y1, z3, x0, y0, z0)
            center = (z0 + z1 + z2 + z3) / 4.0
            if mask == 1:
                pairs = [(0, 3)]
            elif mask == 2:
                pairs = [(0, 1)]
            elif mask == 3:
                pairs = [(1, 3)]
            elif mask == 4:
                pairs = [(1, 2)]
            elif mask == 5:
                pairs = [(0, 1), (2, 3)] if center >= level else [(0, 3), (1, 2)]
            elif mask == 6:
                pairs = [(0, 2)]
            elif mask == 7:
                pairs = [(2, 3)]
            elif mask == 8:
                pairs = [(2, 3)]
            elif mask == 9:
                pairs = [(0, 2)]
            elif mask == 10:
                pairs = [(0, 3), (1, 2)] if center >= level else [(0, 1), (2, 3)]
            elif mask == 11:
                pairs = [(1, 2)]
            elif mask == 12:
                pairs = [(1, 3)]
            elif mask == 13:
                pairs = [(0, 1)]
            else:  # mask == 14
                pairs = [(0, 3)]
            for a, b in pairs:
                if e[a] is not None and e[b] is not None:
                    segments.append((e[a], e[b]))
    return segments


def _chain_segments(segments):
    if not segments:
        return []

    def key(p):
        return (round(float(p[0]), 6), round(float(p[1]), 6))

    adj = defaultdict(list)
    for idx, (a, b) in enumerate(segments):
        ka, kb = key(a), key(b)
        if ka == kb:
            continue
        adj[ka].append((kb, idx))
        adj[kb].append((ka, idx))
    used = [False] * len(segments)

    def walk(start):
        chain = [start]
        cur = start
        guard = 0
        while True:
            nxt = None
            for nb, idx in adj[cur]:
                if not used[idx]:
                    used[idx] = True
                    nxt = (nb, idx)
                    break
            if nxt is None:
                break
            nb, _idx = nxt
            chain.append(nb)
            cur = nb
            if cur == start:
                break
            guard += 1
            if guard > len(segments) + 2:
                break
        return [[float(p[0]), float(p[1])] for p in chain]

    chains = []
    for start in [k for k in adj if len(adj[k]) == 1]:
        if any(not used[idx] for _, idx in adj[start]):
            chain = walk(start)
            if len(chain) >= 2:
                chains.append(chain)
    for start in list(adj.keys()):
        if any(not used[idx] for _, idx in adj[start]):
            chain = walk(start)
            if len(chain) >= 2:
                chains.append(chain)
    return chains


def contour(window: str, interval: float, grid: float | None = None, draw: bool = False,
            layer: str = "CASS3D_CONTOUR", max_points: int = 250000,
            timeout: float = 180.0, cass: bool = False, index_every: int = 5,
            intermediate: bool = False, labels: bool = False,
            label_layer: str = "ZJ", label_height: float = 2.0) -> dict:
    try:
        x1, y1, x2, y2 = _parse_window(window)
    except CliError as e:
        return fail(str(e))
    if interval <= 0:
        return fail("interval must be > 0")
    if index_every <= 0:
        return fail("index-every must be > 0")
    if labels and label_height <= 0:
        return fail("label-height must be > 0")
    if grid is None or grid <= 0:
        grid = interval
    nx = max(2, int(math.ceil((x2 - x1) / grid)) + 1)
    ny = max(2, int(math.ceil((y2 - y1) / grid)) + 1)
    total = nx * ny
    if max_points <= 0 or total > max_points:
        return fail(f"grid has {total} vertices (max-points={max_points}); increase --grid or --max-points")
    xs = [x1 + (x2 - x1) * i / (nx - 1) for i in range(nx)]
    ys = [y1 + (y2 - y1) * j / (ny - 1) for j in range(ny)]
    samples = [[x, y] for y in ys for x in xs]
    zr = get_z(samples)
    if not zr.get("ok"):
        return zr
    zlist = zr.get("points") or []
    if len(zlist) != total:
        return fail("bridge returned a different point count", expected=total, got=len(zlist))
    vals = [[None] * nx for _ in range(ny)]
    for idx, item in enumerate(zlist):
        if item.get("ok"):
            vals[idx // nx][idx % nx] = float(item.get("z"))
    flat = [v for row in vals for v in row if v is not None]
    if not flat:
        return fail("no valid model elevations in the requested window")
    zmin, zmax = min(flat), max(flat)

    k0 = int(math.ceil(zmin / interval - 1e-9))
    k1 = int(math.floor(zmax / interval + 1e-9))
    plan = []
    for k in range(k0, k1 + 1):
        plan.append((round(k * interval, 10),
                     "index" if k % index_every == 0 else "first"))
    if intermediate:
        half = interval / 2.0
        q0 = int(math.ceil(zmin / half - 1e-9))
        q1 = int(math.floor(zmax / half + 1e-9))
        for q in range(q0, q1 + 1):
            if q % 2 == 0:
                continue
            plan.append((round(q * half, 10), "intermediate"))
    if not plan:
        return fail("no contour level falls inside the sampled elevation range; use a smaller interval")
    by_level = {}
    for level, kind in plan:
        key = round(level, 9)
        if key not in by_level:
            by_level[key] = (level, kind)
    plan = [by_level[k] for k in sorted(by_level)]
    if len(plan) > 5000:
        return fail(f"too many contour levels ({len(plan)}); increase --interval")

    contours = []
    polyline_count = 0
    for level, kind in plan:
        segments = _marching_squares_level(vals, xs, ys, level)
        chains = _chain_segments(segments)
        if chains:
            item = {"level": level, "kind": kind, "count": len(chains),
                    "polylines": chains}
            if cass:
                item["code"] = _CASS_CONTOUR_CODES[kind]
            contours.append(item)
            polyline_count += len(chains)
    result = ok({
        "window": [x1, y1, x2, y2],
        "interval": interval,
        "grid": grid,
        "nx": nx,
        "ny": ny,
        "vertices": total,
        "valid_vertices": len(flat),
        "z_min": round(zmin, 6),
        "z_max": round(zmax, 6),
        "style": "cass" if cass else "3d",
        "index_every": index_every,
        "intermediate": intermediate,
        "level_count": len(contours),
        "polyline_count": polyline_count,
        "contours": contours,
    })
    if draw:
        if contours:
            if cass:
                specs = _cass_contour_specs()
                drawn = _draw_cass_contour_features(contours, specs, timeout=timeout)
            else:
                drawn = _draw_contour_polylines(contours, layer, timeout=timeout)
            result["drawn"] = drawn
            if not drawn.get("ok"):
                result["ok"] = False
        else:
            result["drawn"] = {"ok": True, "count": 0}
    if labels:
        if contours:
            label_res = _draw_contour_labels(contours, label_layer, label_height, timeout=timeout)
            result["labels_drawn"] = label_res
            if not label_res.get("ok"):
                result["ok"] = False
        else:
            result["labels_drawn"] = {"ok": True, "count": 0}
    return result


# ---------------------------------------------------------------------------
# daemon side
# ---------------------------------------------------------------------------

FRIDA_JS = r"""
let mod = null;
let obj = null;
let modelOpen = false;
let modelPath = '';
let viewerHwnd = '0';
let ownsObject = false;
let attached = false;
let contextPtr = null;
let mainHwnd = null;
let mainZPending = null;
let mainZSeq = 0;
let mainZMsgId = 0;
const CASS3D_ARX_CONTEXT_VTABLE_RVA = 0x37a958;
let ctorFn = null, viewerFn = null, openFn = null, closeFn = null, getZFn = null, dtorFn = null;
function resolveExports() {
  if (mod && ctorFn) return true;
  mod = Process.enumerateModules().find(m => m.name.toLowerCase() === 'cass3d.dll');
  if (!mod) return false;
  function find(prefix) {
    for (const e of mod.enumerateExports()) if (e.name.indexOf(prefix) === 0) return e.address;
    return null;
  }
  const c = find('??0CCass3D@@');
  const v = find('?create3DViewer@CCass3D@@');
  const o = find('?openModel@CCass3D@@');
  const z = find('?getZ@CCass3D@@');
  const cl = find('?closeModel@CCass3D@@');
  const de = find('??1CCass3D@@');
  if (!c || !v || !o || !z || !cl) {
    return false;
  }
  ctorFn = new NativeFunction(c, 'pointer', ['pointer']);
  viewerFn = new NativeFunction(v, 'void', ['pointer', 'pointer']);
  openFn = new NativeFunction(o, 'uchar', ['pointer', 'pointer']);
  getZFn = new NativeFunction(z, 'uchar', ['pointer', 'double', 'double', 'pointer', 'int', 'int']);
  closeFn = new NativeFunction(cl, 'void', ['pointer']);
  if (de) dtorFn = new NativeFunction(de, 'void', ['pointer']);
  return true;
}
function ensureObj(hwnd) {
  if (obj) return;
  obj = Memory.alloc(0x20);
  ctorFn(obj);
  ownsObject = true;
  attached = false;
  contextPtr = null;
  const hb = Memory.alloc(8);
  hb.writePointer(ptr(hwnd));
  viewerFn(obj, hb);
  viewerHwnd = hb.readPointer().toString();
}
function fail(error, extra) {
  const out = {ok:false, error:String(error)};
  if (extra && typeof extra === 'object') {
    for (const k in extra) out[k] = extra[k];
  }
  return out;
}
function refreshAttachedObj() {
  if (attached && contextPtr) {
    try {
      const p = contextPtr.add(0x158).readPointer();
      obj = p.isNull() ? null : p;
    } catch (e) { obj = null; }
  }
  return obj;
}
function directGetZ(points) {
  const o = refreshAttachedObj();
  if (!o) return {ok:false, error:'no model opened'};
  const out = [];
  const z = Memory.alloc(8);
  for (const p of points) {
    z.writeDouble(0);
    const r = getZFn(o, p[0], p[1], z, 0, 0);
    out.push({x:p[0], y:p[1], ok:!!r, z:r ? z.readDouble() : 0});
  }
  return {ok:true, points:out};
}
function mainThreadGetZ(points) {
  return new Promise(function (resolve) {
    if (!attached) {
      try { return resolve(directGetZ(points)); } catch (e) { return resolve(fail(e)); }
    }
    if (!mainHwnd) return resolve(fail('main window handle not set; use the attach command'));
    if (mainZPending) return resolve(fail('another attached getZ request is pending'));
    const reqId = ++mainZSeq;
    let hookId = null, done = false;
    function finalize(res) {
      if (done) return;
      done = true;
      if (hookId !== null) { try { Interceptor.detach(hookId); } catch (e) {} hookId = null; }
      if (mainZPending && mainZPending.id === reqId) mainZPending = null;
      resolve(res);
    }
    try {
      const user32 = Process.getModuleByName('user32.dll');
      const getLong = new NativeFunction(user32.getExportByName('GetWindowLongPtrW'),
                                         'pointer', ['pointer', 'int']);
      const post = new NativeFunction(user32.getExportByName('PostMessageW'),
                                      'int', ['pointer', 'uint', 'pointer', 'pointer']);
      const proc = getLong(mainHwnd, -4);
      if (!proc || proc.isNull()) return finalize(fail('main window WndProc not found'));
      const msgId = mainZMsgId;
      if (!msgId) return finalize(fail('main-thread message id not set'));
      mainZPending = {id:reqId, points:points, finalize:finalize};
      hookId = Interceptor.attach(proc, {
        onEnter(args) {
          try {
            if (!mainZPending || mainZPending.id !== reqId) return;
            if (args[1].toInt32() !== msgId) return;
            const req = mainZPending;
            let res;
            try { res = directGetZ(req.points); } catch (e) { res = fail(e); }
            req.finalize(res);
          } catch (e) {}
        }
      });
      const sent = post(mainHwnd, msgId, ptr(0), ptr(0));
      if (!sent) return finalize(fail('PostMessageW failed'));
      setTimeout(function () {
        if (mainZPending && mainZPending.id === reqId) finalize(fail('main-thread getZ timed out'));
      }, 120000);
    } catch (e) { return finalize(fail(e)); }
  });
}
rpc.exports = {
  setMainWindow: function (hwnd, msgId) {
    try {
      mainHwnd = ptr(hwnd);
      mainZMsgId = msgId;
      return {ok:true, hwnd:mainHwnd.toString(), message_id:mainZMsgId};
    } catch (e) { return fail(e); }
  },
  ping: function () {
    const loaded = resolveExports();
    const cur = loaded ? refreshAttachedObj() : null;
    return {ok:loaded, module_loaded:loaded, model_open:modelOpen && !!cur, model:modelPath,
            viewer_hwnd:viewerHwnd, attached:attached,
            context:contextPtr ? contextPtr.toString() : null};
  },
  openModel: function (path, hwnd) {
    try {
      if (!resolveExports()) return fail('Cass3D.dll exports not found');
      if (attached) return fail('bridge is attached to a CASS3D UI instance; use stop then open for a managed model');
      if (!obj) ensureObj(hwnd);
      if (modelOpen) {
        try { closeFn(obj); } catch (e) {}
        modelOpen = false;
        modelPath = '';
      }
      const p = Memory.allocUtf8String(path);
      const r = openFn(obj, p);
      modelOpen = !!r;
      modelPath = r ? path : '';
      return {ok:true, open_model:!!r, model_open:modelOpen, model:modelPath, viewer_hwnd:viewerHwnd};
    } catch (e) { return fail(e); }
  },
  closeModel: function () {
    try {
      if (attached) return fail('bridge is attached to a CASS3D UI instance; close the model in CASS3D instead');
      if (obj && modelOpen) closeFn(obj);
      modelOpen = false;
      modelPath = '';
      return {ok:true, model_open:false};
    } catch (e) { return fail(e); }
  },
  getZ: function (x, y) {
    try {
      if (!resolveExports()) return fail('Cass3D.dll exports not found');
      if (!modelOpen) return fail('no model opened');
      if (attached) {
        return mainThreadGetZ([[x, y]]).then(function (res) {
          if (!res || !res.ok || !res.points || !res.points.length) {
            return res || fail('main-thread getZ failed');
          }
          const p = res.points[0];
          return p.ok ? {ok:true, ok_z:true, z:p.z} : {ok:false, error:'point not in model'};
        });
      }
      const o = refreshAttachedObj();
      if (!o) return fail('no model opened');
      const out = Memory.alloc(8);
      out.writeDouble(0);
      const r = getZFn(o, x, y, out, 0, 0);
      return r ? {ok:true, ok_z:true, z:out.readDouble()} : {ok:false, error:'point not in model'};
    } catch (e) { return fail(e); }
  },
  getZBatch: function (points) {
    try {
      if (!resolveExports()) return fail('Cass3D.dll exports not found');
      if (!modelOpen) return fail('no model opened');
      const o = refreshAttachedObj();
      if (!o) return fail('no model opened');
      if (attached) return mainThreadGetZ(points);
      return directGetZ(points);
    } catch (e) { return fail(e); }
  },
  attachExisting: function (selectIndex, selectContext, vtableRva) {
    return new Promise(function (resolve) {
      try {
        if (!resolveExports()) return resolve(fail('Cass3D.dll exports not found'));
        if (attached && obj) {
          return resolve({ok:true, attached:true, already:true, context:contextPtr.toString(),
                          object:obj.toString(), vtable:null});
        }
        if (obj && ownsObject) {
          return resolve(fail('bridge owns a CCass3D object; stop the bridge before attaching'));
        }
        const arx = Process.enumerateModules().find(m => m.name.toLowerCase() === 'cass3d.arx');
        if (!arx) return resolve(fail('cass3d.arx not loaded'));
        let rva = CASS3D_ARX_CONTEXT_VTABLE_RVA;
        if (vtableRva !== null && vtableRva !== undefined) {
          const n = Number(vtableRva);
          if (!isFinite(n) || n < 0) return resolve(fail('invalid vtable RVA'));
          rva = n;
        }
        const vtable = arx.base.add(rva);
        const pattern = vtable.toMatchPattern();
        const ranges = Process.enumerateRanges('rw-');
        let i = 0, done = false;
        const candidates = [];
        function candList() {
          return candidates.map(function (c, idx) {
            return {index:idx, context:c.context.toString(), object:c.object.toString()};
          });
        }
        function finish() {
          if (done) return;
          done = true;
          if (!candidates.length) {
            return resolve(fail('CASS3D UI instance not found; load a model in CASS3D first'));
          }
          let chosen = null, chosenIndex = -1;
          if (selectContext !== null && selectContext !== undefined && String(selectContext).length) {
            let target = null;
            try { target = ptr(String(selectContext)); }
            catch (e) { return resolve(fail('invalid context pointer', {candidates:candList()})); }
            for (let j = 0; j < candidates.length; j++) {
              if (candidates[j].context.equals(target)) {
                chosen = candidates[j];
                chosenIndex = j;
                break;
              }
            }
            if (!chosen) {
              return resolve(fail('no CASS3D context matches the requested pointer',
                {requested_context:String(selectContext), candidates:candList()}));
            }
          } else {
            let idx = 0;
            if (selectIndex !== null && selectIndex !== undefined) {
              const n = Number(selectIndex);
              if (!isFinite(n) || Math.floor(n) !== n) {
                return resolve(fail('invalid instance index', {candidates:candList()}));
              }
              idx = n;
            }
            if (idx < 0 || idx >= candidates.length) {
              return resolve(fail('CASS3D instance index out of range',
                {index:idx, candidate_count:candidates.length, candidates:candList()}));
            }
            chosen = candidates[idx];
            chosenIndex = idx;
          }
          try {
            obj = chosen.object;
            ownsObject = false;
            attached = true;
            contextPtr = chosen.context;
            modelOpen = true;
            modelPath = '(CASS3D UI attached)';
            viewerHwnd = '0';
            resolve({ok:true, attached:true, context:chosen.context.toString(),
                     object:chosen.object.toString(), vtable:vtable.toString(),
                     selected_index:chosenIndex, candidate_count:candidates.length,
                     candidates:candList()});
          } catch (e) { resolve(fail(e)); }
        }
        function next() {
          if (done) return;
          if (i >= ranges.length) return finish();
          const r = ranges[i++];
          Memory.scan(r.base, r.size, pattern, {
            onMatch: function (m) {
              try {
                const ctx = m && m.address ? m.address : m;
                const p = ctx.add(0x158).readPointer();
                if (p.isNull()) return;
                for (const c of candidates) if (c.context.equals(ctx)) return;
                candidates.push({context:ctx, object:p});
              } catch (e) {}
            },
            onComplete: function () { next(); },
            onError: function () { next(); }
          });
        }
        next();
      } catch (e) { resolve(fail(e)); }
    });
  },
  shutdown: function () {
    try {
      if (ownsObject) {
        if (obj && modelOpen) closeFn(obj);
        if (obj && dtorFn) { try { dtorFn(obj); } catch (e) {} }
      }
      obj = null; ownsObject = false; attached = false; contextPtr = null;
      modelOpen = false; modelPath = ''; viewerHwnd = '0';
      return {ok:true};
    } catch (e) { return fail(e); }
  }
};
"""


def _daemon_serve(pid: int, hwnd: int, state_path: Path) -> int:
    try:
        import frida
    except Exception as e:  # noqa: BLE001
        print(f"frida import failed: {type(e).__name__}: {e}", flush=True)
        return 2
    token = secrets.token_hex(24)
    session = None
    script = None
    server = None
    stop = {"flag": False}
    port = 0
    try:
        session = frida.attach(pid)
        script = session.create_script(FRIDA_JS)

        def on_message(message, data):
            if message.get("type") == "error":
                print("FRIDA_SCRIPT_ERROR", message.get("stack", message), flush=True)

        def on_detached(*args):
            stop["flag"] = True

        script.on("message", on_message)
        try:
            session.on("detached", on_detached)
        except Exception:
            pass
        script.load()
        # Verify that the module is available before advertising readiness.
        ping = script.exports_sync.ping()
        if not ping or not ping.get("ok"):
            raise RuntimeError("Cass3D.dll exports not found in target process")
        msg_id = 0
        try:
            import ctypes
            msg_name = "CASS3D_BRIDGE_GETZ_V1_" + token[:16]
            msg_id = int(ctypes.windll.user32.RegisterWindowMessageW(ctypes.c_wchar_p(msg_name)))
        except Exception as e:  # noqa: BLE001
            print(f"RegisterWindowMessageW failed: {type(e).__name__}: {e}", flush=True)
        if not msg_id:
            msg_id = 0x85A5
        try:
            script.exports_sync.set_main_window(hwnd, msg_id)
        except Exception as e:  # noqa: BLE001
            print(f"set_main_window failed: {type(e).__name__}: {e}", flush=True)
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        server.settimeout(0.5)
        port = server.getsockname()[1]
        state = {
            "daemon_pid": os.getpid(),
            "cass_pid": pid,
            "hwnd": hwnd,
            "port": port,
            "token": token,
            "started_at": time.time(),
        }
        tmp = state_path.with_suffix(state_path.suffix + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, state_path)
        print(f"CASS3D_BRIDGE_READY pid={os.getpid()} cass_pid={pid} port={port}", flush=True)

        while not stop["flag"]:
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                with contextlib.suppress(Exception):
                    conn.settimeout(300.0)
                data = bytearray()
                while b"\n" not in data:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                    if len(data) > 4_000_000:
                        break
                if not data:
                    continue
                try:
                    req = json.loads(data.split(b"\n", 1)[0].decode("utf-8"))
                except Exception as e:  # noqa: BLE001
                    resp = fail(f"bad request: {type(e).__name__}: {e}")
                else:
                    resp = {"ok": False, "error": "bad token"}
                    if req.get("token") == token:
                        cmd = req.get("cmd")
                        try:
                            if cmd == "ping":
                                resp = script.exports_sync.ping()
                            elif cmd == "attach_existing":
                                idx = req.get("index")
                                rva = req.get("vtable_rva")
                                if idx is not None:
                                    idx = int(idx)
                                if rva is not None:
                                    rva = int(rva)
                                resp = script.exports_sync.attach_existing(idx, req.get("context"), rva)
                            elif cmd == "open_model":
                                resp = script.exports_sync.open_model(str(req.get("path", "")), hwnd)
                            elif cmd == "close_model":
                                resp = script.exports_sync.close_model()
                            elif cmd == "get_z_batch":
                                pts = req.get("points") or []
                                if not isinstance(pts, list):
                                    resp = fail("points must be a list")
                                else:
                                    resp = script.exports_sync.get_z_batch(pts)
                            elif cmd == "shutdown":
                                resp = script.exports_sync.shutdown()
                                stop["flag"] = True
                            else:
                                resp = fail(f"unknown command: {cmd}")
                        except Exception as e:  # noqa: BLE001
                            resp = fail(f"CASS3D RPC failed: {type(e).__name__}: {e}")
                try:
                    conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                except Exception:
                    pass
        return 0
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 1
    finally:
        with contextlib.suppress(Exception):
            if script is not None:
                script.unload()
        with contextlib.suppress(Exception):
            if session is not None:
                session.detach()
        with contextlib.suppress(Exception):
            if server is not None:
                server.close()
        with contextlib.suppress(Exception):
            _remove_state(os.getpid())


def _serve_cli() -> int:
    ap = argparse.ArgumentParser(prog="casscli.cass3d")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--hwnd", type=int, required=True)
    ap.add_argument("--state", required=True)
    args = ap.parse_args()
    if not args.serve:
        ap.error("this module is a bridge daemon; use --serve")
    return _daemon_serve(args.pid, args.hwnd, Path(args.state))


if __name__ == "__main__":
    raise SystemExit(_serve_cli())
