# -*- coding: utf-8 -*-
"""CASS TFZS (图幅整饰) dialog automation, driven through the focus-free
command channel for prompts and Win32 messages for the modal dialog.

Reverse-engineered entry (from CASS system/ACAD.cuix menu macros):
    标准图幅 50x40 -> tfzs;1;
    标准图幅 50x50 -> tfzs;2;
    任意图幅        -> tfzs;3;
    倾斜图幅        -> tfzs;4;

Prompts after the command: 绘图比例尺 <500> [Enter], 定义方式 <1> [Enter],
then the modal dialog "图幅整饰" (#32770) with Edit/Static/Button child windows.
All dialog I/O uses SendMessageW with unicode buffers (no PyMakeBuffer, no clicks
on screen coordinates).
"""
from __future__ import annotations

import ctypes
import time

from . import live
from .util import CliError, acad_processes, fail, ok, runtime_lock

MODES = {"std50x40": 1, "std50x50": 2, "any": 3, "tilted": 4}

_USER32 = ctypes.windll.user32
_WM_SETTEXT = 0x000C
_WM_GETTEXT = 0x000D
_WM_GETTEXTLENGTH = 0x000E
_BM_CLICK = 0x00F5
_BM_GETCHECK = 0x00F0
_BM_SETCHECK = 0x00F1


def _get_text(h: int) -> str:
    n = _USER32.SendMessageW(h, _WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(int(n) + 2)
    _USER32.SendMessageW(h, _WM_GETTEXT, int(n) + 1, buf)
    return buf.value


def _set_text(h: int, text: str) -> None:
    _USER32.SendMessageW(h, _WM_SETTEXT, 0, ctypes.c_wchar_p(str(text)))


def _acad_pids():
    return set(acad_processes())


def _find_dialog(timeout: float = 12.0, title_key: str = "图幅"):
    import win32gui
    import win32process

    pids = _acad_pids()
    end = time.time() + timeout
    while time.time() < end:
        found = []

        def cb(h, _):
            try:
                if not win32gui.IsWindowVisible(h):
                    return True
                if win32gui.GetClassName(h) != "#32770":
                    return True
                _, pid = win32process.GetWindowThreadProcessId(h)
                if pid not in pids:
                    return True
                txt = _get_text(h)
                if title_key in txt:
                    found.append(h)
            except Exception:
                pass
            return True

        win32gui.EnumWindows(cb, None)
        if found:
            return found[0]
        time.sleep(0.4)
    return None


def _children(dlg: int):
    import win32gui

    out = []

    def cb(h, _):
        try:
            out.append((int(h), win32gui.GetClassName(h), _get_text(h), win32gui.GetWindowRect(h)))
        except Exception:
            pass
        return True

    win32gui.EnumChildWindows(dlg, cb, None)
    return out


def _center(rect):
    return ((rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0)


def _norm(s: str) -> str:
    return s.replace("：", ":").replace(" ", "").replace("\n", "").replace("\r", "").strip()


def _edit_near(elist, label: str):
    """Find the Edit whose center is to the right of the Static label (same row)."""
    anchor = None
    for h, cls, txt, rect in elist:
        if cls == "Static" and _norm(txt) == _norm(label):
            anchor = rect
            break
    if anchor is None:
        return None
    ax, ay = _center(anchor)
    best, bestd = None, 1e18
    for h, cls, txt, rect in elist:
        if cls == "Edit":
            ex, ey = _center(rect)
            if ex > ax and abs(ey - ay) < 22:
                d = (ex - ax) ** 2 + (ey - ay) ** 2
                if d < bestd:
                    bestd, best = d, h
    return best


def _button_by(elist, key: str):
    for h, cls, txt, rect in elist:
        if cls == "Button" and _norm(key) in _norm(txt):
            return h
    return None


def _button_text_after_label(elist, label: str):
    """Staff edits sit to the right of their Static label (测量员/绘图员/...)."""
    return _edit_near(elist, label)


def _fill_dialog(dlg: int, *, title, width_dm, height_dm, east, north,
                 rounding, delete_outside, crosshair_round, strip_band,
                 staff: dict) -> dict:
    elist = _children(dlg)
    if not elist:
        raise CliError("图幅整饰 dialog has no child controls")

    edits = [c for c in elist if c[1] == "Edit"]
    if not edits:
        raise CliError("dialog has no Edit controls")
    # The first Edit is the 图名 field (topmost, directly under the 图名 button).
    title_edit = edits[0][0]

    fields = []
    if title is not None:
        fields.append(("图名", title_edit, title))
    if width_dm is not None:
        h = _edit_near(elist, "横向：")
        if h is None:
            raise CliError("could not locate 横向 field")
        fields.append(("横向", h, f"{float(width_dm):g}"))
    if height_dm is not None:
        h = _edit_near(elist, "纵向：")
        if h is None:
            raise CliError("could not locate 纵向 field")
        fields.append(("纵向", h, f"{float(height_dm):g}"))
    if east is not None:
        h = _edit_near(elist, "东:")
        if h is None:
            raise CliError("could not locate 东 field")
        fields.append(("东", h, f"{float(east):g}"))
    if north is not None:
        h = _edit_near(elist, "北:")
        if h is None:
            raise CliError("could not locate 北 field")
        fields.append(("北", h, f"{float(north):g}"))
    for label, value in (staff or {}).items():
        if label not in ("测量员", "绘图员", "检查员", "审核员"):
            raise CliError(f"unknown staff field: {label}")
        h = _button_text_after_label(elist, label)
        if h is None:
            raise CliError(f"could not locate staff field: {label}")
        fields.append((label, h, str(value)))

    def _same(tag, want, got):
        if tag in ("横向", "纵向", "东", "北"):
            try:
                return abs(float(want) - float(got)) < 1e-6
            except ValueError:
                return False
        return str(want) == str(got)

    for _ in range(3):
        for tag, h, val in fields:
            _set_text(h, val)
        time.sleep(0.25)
        bad = [tag for tag, h, val in fields if not _same(tag, val, _get_text(h))]
        if not bad:
            break
    else:
        raise CliError(f"dialog field verification failed: {bad}")

    # Rounding radio group.
    rmap = {
        "none": "不取整",
        "sheet": "取整到图幅",
        "ten": "取整到十米",
        "meter": "取整到米",
    }
    if rounding not in rmap:
        raise CliError(f"unknown rounding mode: {rounding}")
    h_round = _button_by(elist, rmap[rounding])
    if h_round is None:
        raise CliError(f"rounding option not found: {rmap[rounding]}")
    if _USER32.SendMessageW(h_round, _BM_GETCHECK, 0, 0) != 1:
        _USER32.SendMessageW(h_round, _BM_CLICK, 0, 0)
        time.sleep(0.2)
    if _USER32.SendMessageW(h_round, _BM_GETCHECK, 0, 0) != 1:
        raise CliError("failed to select rounding option")

    for key, want in (("删除图框外实体", bool(delete_outside)),
                      ("十字丝位置取整", bool(crosshair_round)),
                      ("去除坐标带号", bool(strip_band))):
        h = _button_by(elist, key)
        if h is None:
            if want:
                raise CliError(f"checkbox not found: {key}")
            continue
        cur = _USER32.SendMessageW(h, _BM_GETCHECK, 0, 0)
        if int(cur) != int(want):
            _USER32.SendMessageW(h, _BM_CLICK, 0, 0)
            time.sleep(0.15)
            cur = _USER32.SendMessageW(h, _BM_GETCHECK, 0, 0)
        if int(cur) != int(want):
            raise CliError(f"failed to set checkbox {key} to {want}")

    h_ok = _button_by(elist, "确认")
    if h_ok is None:
        raise CliError("确认 button not found")
    _USER32.SendMessageW(h_ok, _BM_CLICK, 0, 0)
    return {"fields": [t for t, _, _ in fields], "rounding": rounding}


def cancel_dialog() -> bool:
    dlg = _find_dialog(timeout=1.5)
    if not dlg:
        return False
    elist = _children(dlg)
    h = _button_by(elist, "取消")
    if h:
        _USER32.SendMessageW(h, _BM_CLICK, 0, 0)
        time.sleep(0.8)
        return True
    return False


def run_tfzs(*, mode: str = "any", title: str | None = None,
             width_dm: float | None = None, height_dm: float | None = None,
             east: float | None = None, north: float | None = None,
             scale: float | None = None, rounding: str = "none",
             delete_outside: bool = False, crosshair_round: bool = False,
             strip_band: bool = False, staff: dict | None = None,
             p1: tuple[float, float] | None = None, p2: tuple[float, float] | None = None,
             timeout: float = 120.0) -> dict:
    if mode not in MODES:
        raise CliError(f"unknown mode: {mode} (expected one of {list(MODES)})")
    if mode == "tilted" and (p1 is None or p2 is None):
        return fail("tilted mode requires --p1 x,y and --p2 x,y (two points defining the rotation)")
    num = MODES[mode]

    with runtime_lock(timeout=timeout):
        try:
            live.clear_command()
        except Exception as e:  # noqa: BLE001
            return fail(f"cannot reach CASS window: {e}")
        if _find_dialog(timeout=1.0):
            return fail("a 图幅整饰 dialog is already open; close it before calling tfzs")
        try:
            before = live.info(timeout=15.0)
        except Exception:
            before = {}
        e0 = before.get("entities")

        live._post_expression(f"tfzs {num}")
        time.sleep(1.2)

        # Observed prompt flows (from the UIA command history, CASS 10.1):
        #   tfzs 3 (任意图幅): prompt 选择任意图框定义方式<1> -> Enter -> dialog
        #   tfzs 4 (倾斜图幅): dialog directly; after OK it asks for two angle
        #                      points (第一点/第二点) and the rotate-text question
        #   tfzs 1/2 (标准图幅): dialog directly (no prompt)
        dlg = _find_dialog(timeout=2.5)
        if not dlg and mode == "any":
            live.post_raw("" if scale is None else f"{float(scale):g}")
            time.sleep(1.2)
            dlg = _find_dialog(timeout=8.0)
        if not dlg and mode in ("std50x40", "std50x50"):
            # be tolerant: one accepting Enter if this build asks a prompt
            live.post_raw("")
            time.sleep(1.0)
            dlg = _find_dialog(timeout=8.0)
        if not dlg:
            return fail("图幅整饰 dialog did not appear after 'tfzs' command",
                        mode=mode, command=f"tfzs {num}")

        try:
            fill = _fill_dialog(dlg, title=title, width_dm=width_dm, height_dm=height_dm,
                                east=east, north=north, rounding=rounding,
                                delete_outside=delete_outside, crosshair_round=crosshair_round,
                                strip_band=strip_band, staff=staff or {})
        except Exception as e:  # noqa: BLE001
            cancel_dialog()
            return fail(f"dialog fill failed: {e}", mode=mode)

        time.sleep(1.5)
        if mode == "tilted":
            # after 确认: 第一点 -> 第二点 -> 是否旋转点状地物和文字 <1>
            live.post_raw(f"{float(p1[0]):.3f},{float(p1[1]):.3f}")
            time.sleep(1.6)
            live.post_raw(f"{float(p2[0]):.3f},{float(p2[1]):.3f}")
            time.sleep(2.0)
            live.post_raw("")  # accept default <1>
            time.sleep(6.0)
        else:
            time.sleep(3.0)

        # Wait until the drawing settles (entity count stable). No live job may
        # run while the TFZS command is still active: every job starts with ESC,
        # which would cancel the command mid-prompts.
        deadline = time.time() + max(10.0, min(timeout, 90.0))
        last, stable, after = None, 0, None
        while time.time() < deadline:
            cur = live.info(timeout=10.0)
            after = cur
            n = cur.get("entities")
            if n == last:
                stable += 1
                if stable >= 2 and n is not None:
                    break
            else:
                stable, last = 0, n
            time.sleep(1.0)
        added = None
        if isinstance(e0, int) and after and isinstance(after.get("entities"), int):
            added = after["entities"] - e0
        return ok({
            "mode": mode, "command": f"tfzs {num}", "dialog": True,
            "filled": fill, "entities_before": e0,
            "entities_after": after.get("entities") if after else None,
            "added": added,
            "drawing": after.get("drawing") if after else None,
        })
