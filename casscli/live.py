# -*- coding: utf-8 -*-
"""Live layer: drive a running CASS 10.1 / AutoCAD 2016 session focus-free.

Mechanism:
  * AutoCAD's COM SendCommand is focus-dependent and the pre-focus document handle
    goes stale; background CASS queues the text without executing it.
  * Posting WM_CHAR directly to the visible MDIClient child window of the CASS main
    window executes command-line input without changing foreground focus.
  * A small load expression points AutoCAD at <RUNTIME>/inbox/current.lsp; the job
    script uses plain AutoLISP (entget/entmod/entdel) and writes
    <RUNTIME>/outbox/<job-id>.txt.

Protocol:
  CLI writes   <RUNTIME>/inbox/current.lsp   (AutoLISP job, ASCII only)
  CLI posts    (load "<RUNTIME>/inbox/current.lsp")  to MDIClient via WM_CHAR
  LISP writes  <RUNTIME>/outbox/<job-id>.txt (key=value lines)
"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

from .util import (CliError, acad_processes, acad_windows, cass_home, fail,
                   file_sha256, ok, runtime_dir, runtime_lock)


# ---------------------------------------------------------------- window / input
def _cass_hwnd() -> int:
    wins = acad_windows()
    if not wins:
        raise CliError("no visible acad.exe window (open CASS first; the CLI never launches or kills it)")
    return int(wins[0]["hwnd"])


def _mdi_client(hwnd: int) -> int:
    import win32gui
    import win32process

    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    targets = []

    def collect(child, _):
        try:
            if (win32gui.GetClassName(child) == "MDIClient"
                    and win32gui.GetParent(child) == hwnd
                    and win32gui.IsWindowVisible(child)
                    and win32gui.IsWindowEnabled(child)
                    and win32process.GetWindowThreadProcessId(child)[1] == pid):
                targets.append(int(child))
        except Exception:
            pass
        return True

    win32gui.EnumChildWindows(hwnd, collect, None)
    if len(targets) != 1:
        raise CliError(f"MDIClient target not unique: {len(targets)} (modal dialog open or CASS busy)")
    return targets[0]


def _post_expression(expr: str) -> dict:
    """ESC the current command, then post `expr` + Enter as WM_CHAR to MDIClient."""
    import win32gui

    hwnd = _cass_hwnd()
    mdi = _mdi_client(hwnd)
    # Cancel any pending text or active command (focus-free).
    for _ in range(2):
        win32gui.PostMessage(mdi, 0x0100, 0x1B, 0)  # WM_KEYDOWN VK_ESCAPE
        win32gui.PostMessage(mdi, 0x0101, 0x1B, 0)  # WM_KEYUP   VK_ESCAPE
        time.sleep(0.08)
    time.sleep(0.35)
    for ch in expr + "\r":
        win32gui.PostMessage(mdi, 0x0102, ord(ch), 1)  # WM_CHAR
        time.sleep(0.003)
    return {"hwnd": hwnd, "mdi": mdi, "chars": len(expr) + 1}


def post_raw(text: str = "") -> dict:
    """Post text + Enter WITHOUT the leading ESC (for answering command prompts)."""
    import win32gui

    hwnd = _cass_hwnd()
    mdi = _mdi_client(hwnd)
    for ch in text + "\r":
        win32gui.PostMessage(mdi, 0x0102, ord(ch), 1)
        time.sleep(0.004)
    return {"hwnd": hwnd, "mdi": mdi, "chars": len(text) + 1}


def clear_command() -> None:
    """Cancel pending input / active command focus-free (ESC via PostMessage)."""
    import win32gui

    hwnd = _cass_hwnd()
    mdi = _mdi_client(hwnd)
    for _ in range(2):
        win32gui.PostMessage(mdi, 0x0100, 0x1B, 0)
        win32gui.PostMessage(mdi, 0x0101, 0x1B, 0)
        time.sleep(0.08)
    time.sleep(0.35)


def run_command(cmd: str, wait: float = 0.8, timeout: float = 60.0) -> dict:
    """Post a raw command-line string (e.g. '._zoom _e ') focus-free."""
    with runtime_lock():
        info = _post_expression(cmd.rstrip("\r\n"))
        time.sleep(wait)
    return ok({"sent": cmd, "window": info})


def _attach_acad(retries: int = 3):
    """COM attach used only for Documents.Open / doctor (not for triggering jobs)."""
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    last = None
    for _ in range(retries):
        for prog in ("AutoCAD.Application.20", "AutoCAD.Application"):
            try:
                app = win32com.client.GetActiveObject(prog)
                # An empty CASS session has no ActiveDocument yet; opening the first
                # drawing must still be possible. Accessing Documents.Count verifies
                # that the automation collection is usable without requiring a doc.
                _ = app.Documents.Count
                return app, prog
            except Exception as e:  # noqa: BLE001
                last = e
        try:
            clear_command()
        except Exception:
            pass
        time.sleep(0.8)
    raise CliError(f"COM attach failed (CASS busy or closed): {last}")


# ---------------------------------------------------------------- job protocol
def _lisp_string(s: str) -> str:
    s = s.replace("\\", "/").replace('"', '\\"').replace("\r", "").replace("\n", "\\n")
    return '"' + s + '"'


def _write_job_source(jid: str, body: str) -> Path:
    rt = runtime_dir()
    out = (rt / "outbox" / f"{jid}.txt").as_posix()
    tmp_out = out + ".tmp"
    # The result is written to *.tmp and renamed to *.txt only after close, so
    # the Python side can never read a half-flushed result file (race seen with
    # very fast jobs: the file appears at open() before write-line flushes).
    src = (
        "(setq ccl-tmp " + _lisp_string(tmp_out) + " ccl-out " + _lisp_string(out) + ")\n"
        + "(setq ccl-f (open ccl-tmp \"w\"))\n"
        + body.strip() + "\n"
        + "(if ccl-f (close ccl-f))\n"
        + "(if (findfile ccl-tmp) (vl-file-rename ccl-tmp ccl-out))\n"
        + "(princ)\n"
    )
    p = rt / "inbox" / "current.lsp"
    tmp = p.with_suffix(".lsp.tmp")
    # AutoCAD 2016 on Chinese Windows loads LISP files in the system ANSI code
    # page (GBK). Writing ASCII would corrupt Chinese text in draw/text jobs.
    try:
        data = src.encode("gbk", errors="replace")
    except Exception:
        data = src.encode("ascii", errors="replace")
    tmp.write_bytes(data)
    if p.exists():
        try:
            p.unlink()
        except OSError:
            pass
    os.replace(tmp, p)
    return p


def _parse_result(path: Path) -> dict:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("gbk", errors="replace")
    data: dict = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip()
    if data.get("ok") == "1":
        data["ok"] = True
    elif data.get("ok") == "0":
        data["ok"] = False
    return data


def run_job(action: str, body: str, timeout: float = 60.0) -> dict:
    """Write a LISP job, trigger it focus-free, wait for its key=value result."""
    with runtime_lock():
        rt = runtime_dir()
        if os.environ.get("CADCLI_DEBUG_JOB"):
            try:
                (rt / "work" / f"last_job_{action}.lsp").write_text(body, encoding="ascii", errors="replace")
            except OSError:
                pass
        out_dir = rt / "outbox"
        out_dir.mkdir(parents=True, exist_ok=True)
        jid = f"job-{time.time():016.6f}-{os.getpid()}"
        out = out_dir / f"{jid}.txt"
        for stale in (out, Path(str(out) + ".tmp")):
            try:
                stale.unlink()
            except OSError:
                pass
        _write_job_source(jid, body)
        try:
            trigger = _post_expression(f'(load "{(rt / "inbox" / "current.lsp").as_posix()}")')
            started = time.time()
            while time.time() - started < timeout:
                if out.exists():
                    try:
                        data = _parse_result(out)
                    except OSError:
                        # AutoCAD may hold the just-renamed file for a few ms.
                        time.sleep(0.1)
                        continue
                    data.setdefault("ok", False)
                    data["action"] = action
                    data["job"] = jid
                    data["seconds"] = round(time.time() - started, 2)
                    data["trigger"] = trigger
                    if not data.get("ok") and "error" not in data:
                        data["error"] = "LISP job reported failure"
                    return data
                time.sleep(0.15)
            # stale job file: remove so it is not executed later by accident
            try:
                p = rt / "inbox" / "current.lsp"
                if p.exists() and jid in p.read_text(encoding="ascii", errors="ignore"):
                    p.unlink()
            except OSError:
                pass
            return fail(
                f"no LISP result within {timeout:.0f}s - window open? modal dialog? "
                f"check that no dialog blocks CASS (action={action})",
                action=action, job=jid,
            )
        finally:
            try:
                out.unlink()
            except OSError:
                pass


def _ok_lines(*pairs: tuple[str, str]) -> str:
    lines = ["(write-line \"ok=1\" ccl-f)"]
    for k, expr in pairs:
        lines.append(f'(write-line (strcat "{k}=" {expr}) ccl-f)')
    return "\n".join(lines)


# ---------------------------------------------------------------- actions
def ping(timeout: float = 20.0) -> dict:
    body = _ok_lines(
        ("pong", '"1"'),
        ("dwg", '(getvar "DWGNAME")'),
        ("acadver", '(getvar "ACADVER")'),
        ("prefix", '(vl-prin1-to-string (getvar "DWGPREFIX"))'),
    )
    return run_job("ping", body, timeout=timeout)


def status(timeout: float = 20.0) -> dict:
    body = _ok_lines(
        ("drawing", '(getvar "DWGNAME")'),
        ("prefix", '(getvar "DWGPREFIX")'),
        ("layer", '(getvar "CLAYER")'),
        ("dbmod", '(itoa (getvar "DBMOD"))'),
        ("ctab", '(getvar "CTAB")'),
    )
    res = run_job("status", body, timeout=timeout)
    if res.get("ok"):
        res["drawing_name"] = res.get("drawing")
        res["drawing"] = (res.get("prefix", "") + res.get("drawing", "")) if res.get("prefix") else res.get("drawing")
    return res


def info(timeout: float = 30.0) -> dict:
    body = _ok_lines(
        ("drawing", '(getvar "DWGNAME")'),
        ("prefix", '(getvar "DWGPREFIX")'),
        ("layer", '(getvar "CLAYER")'),
        ("dbmod", '(itoa (getvar "DBMOD"))'),
        ("ctab", '(getvar "CTAB")'),
        ("entities", '(itoa (if (setq ccl-ss (ssget "_X")) (sslength ccl-ss) 0))'),
        ("extmin", '(vl-prin1-to-string (getvar "EXTMIN"))'),
        ("extmax", '(vl-prin1-to-string (getvar "EXTMAX"))'),
    )
    res = run_job("info", body, timeout=timeout)
    if res.get("ok"):
        try:
            res["entities"] = int(res.get("entities", "0"))
        except ValueError:
            pass
    return res


def run_lua(code: str, args: dict | None = None, timeout: float = 60.0) -> dict:
    """Execute AutoLISP code in the live drawing (file-based, not Lua)."""
    rt = runtime_dir()
    snippet = rt / "work" / f"eval-{int(time.time() * 1000)}.lsp"
    snippet.write_bytes(code.encode("gbk", errors="replace"))
    p = snippet.as_posix()
    body = (
        f'(setq ccl-r (vl-catch-all-apply (function load) (list {_lisp_string(p)})))\n'
        '(if (vl-catch-all-error-p ccl-r)\n'
        '  (progn (write-line "ok=0" ccl-f)\n'
        '         (write-line (strcat "error=" (vl-catch-all-error-message ccl-r)) ccl-f))\n'
        '  (progn (write-line "ok=1" ccl-f)\n'
        '         (setq ccl-p (vl-catch-all-apply (quote vl-prin1-to-string) (list ccl-r)))\n'
        '         (write-line (strcat "result=" (if (vl-catch-all-error-p ccl-p) "<unprintable>" ccl-p)) ccl-f)))\n'
    )
    res = run_job("eval", body, timeout=timeout)
    res["snippet"] = p
    return res


def eval_file(path: str, timeout: float = 60.0) -> dict:
    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise CliError(f"lisp file not found: {src}")
    return run_lua(src.read_text(encoding="utf-8", errors="replace"), timeout=timeout)


def _active_dbmod(timeout: float = 15.0):
    st = status(timeout=timeout)
    try:
        return st, int(st.get("dbmod", "0"))
    except (ValueError, TypeError):
        return st, None


def _is_dirty(dbmod) -> bool:
    """Bits 1/2 = object/symbol-table edits (real content changes). Bits 4/8/16
    are database-variable/view/window changes, which ZOOM also sets; they should
    not block opening another drawing (COM Documents.Open opens a new window)."""
    return dbmod is not None and (int(dbmod) & 3) != 0


def open_drawing(path: str, timeout: float = 90.0, force: bool = False) -> dict:
    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise CliError(f"file not found: {src}")
    st, dbmod = _active_dbmod()
    if _is_dirty(dbmod) and not force:
        return fail(f"active drawing has unsaved edits (DBMOD={dbmod}); pass --force to discard them",
                    active=st.get("drawing"))
    staged_dir = runtime_dir() / "work" / f"open-{int(time.time() * 1000)}"
    staged_dir.mkdir(parents=True, exist_ok=True)
    staged = staged_dir / ("doc" + src.suffix.lower())
    shutil.copy2(src, staged)
    p = staged.as_posix()
    # Documents.Open via COM is focus-independent and returns after the drawing
    # is loaded (verified 5.1s for a 220KB DWG). The LISP (command "_.OPEN")
    # route left CASS waiting on a command-line prompt, so it is not used.
    try:
        with runtime_lock():
            clear_command()
            app, prog = _attach_acad()
            if force and _is_dirty(dbmod):
                # discard unsaved edits before opening another document
                try:
                    app.ActiveDocument.Close(False)
                except Exception:
                    pass
                time.sleep(0.8)
            doc = app.Documents.Open(p)
        t0 = time.time()
        while doc is None and time.time() - t0 < 10:
            time.sleep(0.3)
        res = ok({"opened": p, "source": str(src), "staged": p, "progid": prog,
                  "document": getattr(doc, "Name", None)})
    except Exception as e:  # noqa: BLE001
        return fail(f"Documents.Open failed: {e}", source=str(src), staged=p)
    deadline = time.time() + min(timeout, 30.0)
    while time.time() < deadline:
        try:
            cur = status(timeout=10.0)
            res["drawing"] = cur.get("drawing")
            res["drawing_name"] = cur.get("drawing_name")
            if str(cur.get("drawing_name", "")).lower() == staged.name.lower():
                res["verified"] = True
                break
        except Exception:
            pass
        time.sleep(0.6)
    return res


def save_drawing(dest: str | None = None, timeout: float = 60.0, backup: bool = True,
                 force: bool = False) -> dict:
    if dest is None:
        body = (
            '(setq ccl-r (vl-catch-all-apply (function (lambda () (vla-Save (vla-get-ActiveDocument (vlax-get-acad-object)))))))\n'
            '(if (vl-catch-all-error-p ccl-r)\n'
            '  (progn (write-line "ok=0" ccl-f) (write-line (strcat "error=" (vl-catch-all-error-message ccl-r)) ccl-f))\n'
            '  (progn (write-line "ok=1" ccl-f) (write-line "saved=current" ccl-f)))\n'
        )
        return run_job("save", body, timeout=timeout)

    dst = Path(dest).expanduser().resolve()
    staged_dir = runtime_dir() / "work" / f"save-{int(time.time() * 1000)}"
    staged_dir.mkdir(parents=True, exist_ok=True)
    staged = staged_dir / "saved.dwg"
    p = staged.as_posix()
    body = (
        f'(setq ccl-r (vl-catch-all-apply (function (lambda () (vla-SaveAs (vla-get-ActiveDocument (vlax-get-acad-object)) {_lisp_string(p)})))))\n'
        '(if (vl-catch-all-error-p ccl-r)\n'
        '  (progn (write-line "ok=0" ccl-f) (write-line (strcat "error=" (vl-catch-all-error-message ccl-r)) ccl-f))\n'
        '  (progn (write-line "ok=1" ccl-f) (write-line (strcat "saved=" ' + _lisp_string(p) + ') ccl-f)))\n'
    )
    res = run_job("save", body, timeout=timeout)
    res["target"] = str(dst)
    if res.get("ok"):
        deadline = time.time() + min(timeout, 30.0)
        while time.time() < deadline and (not staged.exists() or staged.stat().st_size == 0):
            time.sleep(0.4)
        if not staged.exists() or staged.stat().st_size == 0:
            res["ok"] = False
            res["error"] = "SaveAs returned ok but the staged DWG was not written"
            return res
        dst.parent.mkdir(parents=True, exist_ok=True)
        if backup and dst.exists():
            bak = dst.with_name(dst.name + f".bak.{time.strftime('%Y%m%d-%H%M%S')}")
            shutil.copy2(dst, bak)
            res["backup"] = str(bak)
        shutil.copy2(staged, dst)
        res["saved"] = str(dst)
        res["bytes"] = dst.stat().st_size
        res["sha256"] = file_sha256(dst)
    return res


def run_script(path: str, timeout: float = 60.0) -> dict:
    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise CliError(f"script not found: {src}")
    d = runtime_dir() / "work" / f"script-{int(time.time() * 1000)}"
    d.mkdir(parents=True, exist_ok=True)
    staged = d / "run.scr"
    shutil.copy2(src, staged)
    p = staged.as_posix()
    body = (
        f'(setq ccl-r (vl-catch-all-apply (function (lambda () (setvar "FILEDIA" 0) (command "_.SCRIPT" {_lisp_string(p)})))))\n'
        '(if (vl-catch-all-error-p ccl-r)\n'
        '  (progn (write-line "ok=0" ccl-f) (write-line (strcat "error=" (vl-catch-all-error-message ccl-r)) ccl-f))\n'
        '  (progn (write-line "ok=1" ccl-f) (write-line "sent=1" ccl-f)))\n'
    )
    return run_job("run-script", body, timeout=timeout)


def _capture_window(hwnd: int, dest: Path) -> dict:
    import ctypes
    import win32gui
    import win32ui
    from PIL import Image

    if win32gui.IsIconic(hwnd):
        raise CliError("CASS window is minimized; restore it before taking a screenshot")
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    w, h = right - left, bottom - top
    if w <= 0 or h <= 0:
        raise CliError("CASS window has zero size")
    hdc = win32gui.GetWindowDC(hwnd)
    mfc = win32ui.CreateDCFromHandle(hdc)
    sdc = mfc.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    bmp.CreateCompatibleBitmap(mfc, w, h)
    sdc.SelectObject(bmp)
    res = ctypes.windll.user32.PrintWindow(hwnd, sdc.GetSafeHdc(), 2)
    info = bmp.GetInfo()
    bits = bmp.GetBitmapBits(True)
    img = Image.frombuffer("RGB", (info["bmWidth"], info["bmHeight"]), bits, "raw", "BGRX", 0, 1)
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(dest))
    win32gui.DeleteObject(bmp.GetHandle())
    sdc.DeleteDC()
    mfc.DeleteDC()
    win32gui.ReleaseDC(hwnd, hdc)
    if res != 1:
        raise CliError(f"PrintWindow returned {res}")
    return {"width": img.size[0], "height": img.size[1]}


def screenshot(dest: str, zoom_extents: bool = True, timeout: float = 40.0,
               viewport: bool = False) -> dict:
    """Capture the CASS window.

    viewport=False: whole top-level window (ribbon + palettes + drawing area).
    viewport=True : the MDIClient child only (drawing viewport, no UI chrome).
    """
    dst = Path(dest).expanduser().resolve()
    hwnd = _cass_hwnd()
    if zoom_extents:
        try:
            run_command("._zoom _e ", wait=1.2)
        except Exception:
            pass
    target = _mdi_client(hwnd) if viewport else hwnd
    info = _capture_window(target, dst)
    return ok({"saved": str(dst), "bytes": dst.stat().st_size, "viewport": bool(viewport), **info})


# ---------------------------------------------------------------- plot
PLOT_PRESETS = {
    "a2-fullbleed": {"media": "ISO_full_bleed_A2_(594.00_x_420.00_MM)"},
    "a3-fullbleed": {"media": "ISO_full_bleed_A3_(420.00_x_297.00_MM)"},
    "a4-fullbleed": {"media": "ISO_full_bleed_A4_(297.00_x_210.00_MM)"},
}


def _parse_scale(scale) -> tuple[float, float]:
    if isinstance(scale, (tuple, list)) and len(scale) == 2:
        return float(scale[0]), float(scale[1])
    s = str(scale).strip()
    if ":" in s:
        a, b = s.split(":", 1)
        return float(a), float(b)
    return float(s), 1.0


def _parse_window(win) -> tuple[float, float, float, float]:
    if isinstance(win, (tuple, list)) and len(win) == 4:
        return tuple(float(v) for v in win)  # type: ignore[return-value]
    parts = [p for p in str(win).replace(" ", ",").split(",") if p != ""]
    if len(parts) != 4:
        raise CliError("window must be x1,y1,x2,y2")
    return tuple(float(p) for p in parts)  # type: ignore[return-value]


def _parse_point(text: str, label: str) -> tuple[float, float]:
    parts = [p for p in str(text).replace(" ", ",").split(",") if p != ""]
    if len(parts) != 2:
        raise CliError(f"{label} must be x,y")
    return float(parts[0]), float(parts[1])


def _parse_extents(info_res: dict):
    import re

    def nums(s):
        return [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", str(s))]

    try:
        a = nums(info_res.get("extmin", ""))
        b = nums(info_res.get("extmax", ""))
        if len(a) >= 2 and len(b) >= 2:
            return a[0], a[1], b[0], b[1]
    except Exception:
        pass
    raise CliError("could not read drawing extents; pass --window")


def plot_pdf(dest: str, layout: str = "Model", pc3: str = "DWG To PDF.pc3",
             media: str | None = None, window=None, scale=None,
             origin=None, center: bool | None = None, rotation: int | None = None,
             style_sheet: str | None = None, preset: str | None = None,
             timeout: float = 180.0) -> dict:
    """Plot the active drawing to PDF with the DWG To PDF.pc3 device.

    Values follow the ActiveX layout sequence: ConfigName -> CanonicalMediaName
    -> SetWindowToPlot -> PlotType=4 -> SetCustomScale -> CenterPlot/PlotOrigin/
    PlotRotation -> PlotToFile.
    """
    base = dict(PLOT_PRESETS.get(preset, {})) if preset else {}
    if preset and preset not in PLOT_PRESETS:
        raise CliError(f"unknown plot preset: {preset} (one of {list(PLOT_PRESETS)})")
    media = media or base.get("media") or PLOT_PRESETS["a2-fullbleed"]["media"]
    window = window if window is not None else base.get("window")
    scale = scale if scale is not None else base.get("scale", (1.0, 1.0))
    origin = origin if origin is not None else base.get("origin", (0.0, 0.0))
    center = center if center is not None else base.get("center", False)
    rotation = rotation if rotation is not None else base.get("rotation", 0)

    if window is None:
        window = _parse_extents(info(timeout=20.0))
    x1, y1, x2, y2 = _parse_window(window)
    num, den = _parse_scale(scale)
    ox, oy = _parse_point(origin if isinstance(origin, str) else f"{origin[0]},{origin[1]}", "origin")
    rot = int(rotation)

    dst = Path(dest).expanduser().resolve()
    staged_dir = runtime_dir() / "work" / f"plot-{int(time.time() * 1000)}"
    staged_dir.mkdir(parents=True, exist_ok=True)
    staged = staged_dir / "plot.pdf"
    p_pdf = staged.as_posix()

    def safe(s: str) -> str:
        # keep LISP strings simple: the values are validated ASCII
        return s.replace("\\", "/").replace('"', '\\"')

    body_lines = [
        "(vl-load-com)",
        "(setq doc (vla-get-ActiveDocument (vlax-get-acad-object)))",
        f'(setq mlt (vla-item (vla-get-Layouts doc) "{safe(layout)}"))',
        "(setq ccl-r (vl-catch-all-apply (function (lambda ()",
        f'  (vla-put-ConfigName mlt "{safe(pc3)}")',
        f'  (vla-put-CanonicalMediaName mlt "{safe(media)}")',
        "  (setq ll (vlax-safearray-fill (vlax-make-safearray vlax-vbDouble '(0 . 1)) (list "
        + f"{x1:.10g} {y1:.10g}" + ")))",
        "  (setq ur (vlax-safearray-fill (vlax-make-safearray vlax-vbDouble '(0 . 1)) (list "
        + f"{x2:.10g} {y2:.10g}" + ")))",
        "  (vla-SetWindowToPlot mlt ll ur)",
        "  (vla-put-PlotType mlt 4)",
        f"  (vla-SetCustomScale mlt {num:.10g} {den:.10g})",
        f"  (vla-put-CenterPlot mlt {' :vlax-true' if center else ':vlax-false'})",
        "  (setq po (vlax-safearray-fill (vlax-make-safearray vlax-vbDouble '(0 . 1)) (list "
        + f"{ox:.10g} {oy:.10g}" + ")))",
        "  (vla-put-PlotOrigin mlt po)",
        f"  (vla-put-PlotRotation mlt {rot})",
    ]
    if style_sheet:
        body_lines.append(f'  (vla-put-StyleSheet mlt "{safe(style_sheet)}")')
    body_lines += [
        "  (vla-put-ActiveLayout doc mlt)",
        f'  (vla-PlotToFile (vla-get-Plot doc) "{safe(p_pdf)}")',
        "))))",
        '(if (vl-catch-all-error-p ccl-r)',
        '(progn (write-line "ok=0" ccl-f)',
        '(write-line (strcat "error=" (vl-catch-all-error-message ccl-r)) ccl-f))',
        '(progn (write-line "ok=1" ccl-f)',
        '(write-line "step=PlotToFile" ccl-f)))',
    ]
    res = run_job("plot", "\n".join(body_lines), timeout=timeout)
    if not res.get("ok"):
        return res
    deadline = time.time() + min(timeout, 60.0)
    while time.time() < deadline:
        if staged.exists() and staged.stat().st_size > 0:
            break
        time.sleep(0.4)
    if not staged.exists() or staged.stat().st_size == 0:
        return fail("PlotToFile returned ok but the PDF file was not produced",
                    action="plot", target=str(dst), staged=p_pdf)
    head = staged.read_bytes()[:5]
    if head != b"%PDF-":
        return fail(f"output is not a PDF (header={head!r})", target=str(dst))
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(staged, dst)
    data = dst.read_bytes()
    import re as _re
    pages = len(_re.findall(rb"/Type\s*/Page(?![s\w])", data))
    res.update({
        "saved": str(dst), "bytes": dst.stat().st_size, "sha256": file_sha256(dst),
        "pages": pages, "pdf_header": data[:8].decode("latin1", "replace"),
        "settings": {
            "layout": layout, "pc3": pc3, "media": media,
            "window": [x1, y1, x2, y2], "scale": [num, den],
            "origin": [ox, oy], "center": bool(center), "rotation": rot,
            "style_sheet": style_sheet, "preset": preset,
        },
    })
    return res


# ---------------------------------------------------------------- doctor
def doctor() -> dict:
    wins = acad_windows()
    info = {
        "cass_home": str(cass_home()),
        "cass_home_exists": cass_home().is_dir(),
        "acad_pids": acad_processes(),
        "acad_windows": wins,
        "mdi_target": None,
        "trigger": "WM_CHAR -> MDIClient (focus-free); AutoLISP job via (load inbox/current.lsp)",
        "com_attach": None,
        "active_doc": None,
        "progid": None,
        "runtime": str(runtime_dir()),
    }
    if wins:
        try:
            info["mdi_target"] = _mdi_client(int(wins[0]["hwnd"]))
        except Exception as e:  # noqa: BLE001
            info["mdi_error"] = str(e)
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        app = None
        prog = None
        for p in ("AutoCAD.Application.20", "AutoCAD.Application"):
            try:
                app = win32com.client.GetActiveObject(p)
                _ = app.ActiveDocument.Name
                prog = p
                break
            except Exception:
                app = None
        if app is not None:
            info["com_attach"] = True
            info["progid"] = prog
            info["active_doc"] = app.ActiveDocument.Name
        else:
            info["com_attach"] = False
    except Exception as e:  # noqa: BLE001
        info["com_attach"] = False
        info["com_note"] = str(e)
    return ok(info)
