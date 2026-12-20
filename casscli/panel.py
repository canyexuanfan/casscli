# -*- coding: utf-8 -*-
"""CASS right-side feature panel (CASSrightWidget) automation — focus-free.

Reverse-engineered interaction:
  * window: Qt5QWindowIcon "CASSrightWidget" (child of the CASS main frame)
  * UIA Text nodes give the label text and an accurate vertical position, but
    the x coordinates are DPI/scale-shifted; horizontal click positions are
    derived from the actual panel screenshot layout instead:
      - category strip: client x ≈ 203, blocks are 64px tall from y=14
        (文字注记 46, 定位基础 110, 水系设施 174, 居民地 238, ...);
      - content rows (sections/items): click x = 100 for a single full-width
        row (section header), or grid columns 58 / 142 for two-column items
        (grouped by equal rel_y from UIA).
  * Clicks are delivered with PostMessage(WM_LBUTTONDOWN/WM_LBUTTONUP) using
    correct client coordinates — no SetForegroundWindow, no real cursor.
    (PostMessage worked; earlier real-mouse attempts failed because UIA x
    coordinates were used directly.)
  * Clicking an item starts the corresponding CASS command; prompts are then
    driven by the normal focus-free answer/prompt API.
"""
from __future__ import annotations

import ctypes
import re
import time

from . import live
from .util import fail, ok


def _setup_dpi():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


_setup_dpi()

CATEGORY_ORDER = [
    "文字注记", "定位基础", "水系设施", "居民地", "独立地物",
    "交通设施", "管线设施", "境界线", "地貌土质", "植被土质",
]
# geometry derived from the actual 220x1100 panel screenshot
STRIP_X = 203
STRIP_TOP = 14
CAT_H = 64
SINGLE_ROW_X = 100
COL_X = (58, 142)
# Initial launch/search view of CASSrightWidget; this is not a category result.
# Clicking a category too early can leave this content visible, so treat it as
# "category not applied yet" and retry the click.
INITIAL_SEARCH_CONTENT = {
    "坐标定位", "点号定位", "电子平板", "地物匹配", "打开动画效果",
}


def panel_hwnd() -> int | None:
    import win32gui

    main = live._cass_hwnd()
    found = []

    def cb(h, _):
        try:
            if (win32gui.IsWindowVisible(h)
                    and win32gui.GetClassName(h) == "Qt5QWindowIcon"
                    and "CASSrightWidget" in win32gui.GetWindowText(h)):
                found.append(int(h))
        except Exception:
            pass
        return True

    win32gui.EnumChildWindows(main, cb, None)
    return found[0] if found else None


def _requires_panel():
    h = panel_hwnd()
    if not h:
        return None
    return h


def _qt_window_rows() -> tuple[int | None, list[dict]]:
    import win32gui

    main = live._cass_hwnd()
    if not main:
        return None, []
    rows = []

    def cb(h, _):
        try:
            cls = win32gui.GetClassName(h)
            if cls.startswith("Qt"):
                rows.append({
                    "hwnd": int(h),
                    "class": cls,
                    "title": win32gui.GetWindowText(h),
                    "visible": bool(win32gui.IsWindowVisible(h)),
                    "rect": list(win32gui.GetWindowRect(h)),
                })
        except Exception:
            pass
        return True

    win32gui.EnumChildWindows(main, cb, None)
    rows.sort(key=lambda r: (not r["visible"], r["title"], r["hwnd"]))
    return int(main), rows


def qt_windows() -> dict:
    """Inventory Qt child windows under the CASS main frame (read-only)."""
    main, rows = _qt_window_rows()
    if not main:
        return fail("CASS main window not found; start CASS first")
    return ok({"main_hwnd": int(main), "windows": rows, "count": len(rows)})


def qt_controls(title: str | None = None, hwnd: int | None = None) -> dict:
    """Read UIA controls of any Qt child window, including hidden panels."""
    import win32gui
    from pywinauto import Desktop

    _, rows = _qt_window_rows()
    if not rows:
        return fail("no Qt child windows under the CASS main frame")
    target = None
    if hwnd is not None:
        target = next((r for r in rows if r["hwnd"] == int(hwnd)), None)
    elif title:
        candidates = [r for r in rows if r["title"] == title]
        target = next((r for r in candidates if r["visible"]), candidates[0] if candidates else None)
    if target is None:
        return fail("Qt window not found", title=title, hwnd=hwnd,
                    available=[r["title"] for r in rows])
    try:
        w = Desktop(backend="uia").window(handle=target["hwnd"])
        root = w.rectangle()
        rw, rh = max(1, root.width()), max(1, root.height())
        cw, ch = win32gui.GetClientRect(target["hwnd"])[2], win32gui.GetClientRect(target["hwnd"])[3]
        cw, ch = max(1, cw), max(1, ch)
        sx, sy = cw / rw, ch / rh
        controls = []
        for d in w.descendants():
            try:
                text = (d.window_text() or "").replace("\n", "").replace("\r", "")
                ct = d.element_info.control_type
                r = d.element_info.rectangle
                raw_x = (r.left + r.right) / 2.0 - root.left
                cy = ((r.top + r.bottom) / 2.0 - root.top) * sy
                cx = _client_x(raw_x, rw, sx, cw)
                controls.append({
                    "control_type": ct, "text": text or "",
                    "rel_y": int(round(cy)), "client_x": int(round(cx)),
                    "client_y": int(round(cy)),
                    "screen_rect": [r.left, r.top, r.right, r.bottom],
                })
            except Exception:
                pass
        return ok({"window": target, "control_count": len(controls), "controls": controls})
    except Exception as e:  # noqa: BLE001
        return fail(f"UIA control read failed: {type(e).__name__}: {e}")


def _post_click_window(h: int, client_x: int, client_y: int) -> bool:
    import win32gui

    if not h:
        return False
    cw, ch = _client_size(h)
    x = max(0, min(cw - 1, int(client_x)))
    y = max(0, min(ch - 1, int(client_y)))
    lp = (x & 0xFFFF) | ((y & 0xFFFF) << 16)
    win32gui.PostMessage(h, 0x0201, 1, lp)   # WM_LBUTTONDOWN
    time.sleep(0.05)
    win32gui.PostMessage(h, 0x0202, 0, lp)   # WM_LBUTTONUP
    return True


def _post_click(client_x: int, client_y: int) -> bool:
    h = panel_hwnd()
    if not h:
        return False
    return _post_click_window(h, client_x, client_y)


def _client_x(raw_x: float, root_w: float, sx: float, client_w: int) -> float:
    """Qt UIA child x coordinates are shifted right by one window width; correct it.

    The +width offset was verified on this CASS build (category strip UIA x
    2737..2767 -> client 188..218 with width 220).  If the corrected value falls
    outside the client area, fall back to the raw value (some builds may not have
    the offset) so changed window sizes / DPIs still map sensibly.
    """
    corr = (raw_x - root_w) * sx
    if -2 <= corr <= client_w + 2:
        return corr
    raw = raw_x * sx
    if -2 <= raw <= client_w + 2:
        return raw
    return max(0.0, min(float(client_w - 1), corr))


def uia_nodes() -> list[dict]:
    """All Text nodes with DPI/window-size independent client coordinates.

    UIA child rects are compared against the panel UIA root rect and converted
    by fractions of the real win32 client rect, so changing the window size or
    DPI scale does not require re-hardcoding pixel constants.
    """
    h = panel_hwnd()
    if not h:
        return []
    try:
        import win32gui
        from pywinauto import Desktop

        w = Desktop(backend="uia").window(handle=h)
        root = w.rectangle()
        rw, rh = max(1, root.width()), max(1, root.height())
        cw, ch = win32gui.GetClientRect(h)[2], win32gui.GetClientRect(h)[3]
        cw, ch = max(1, cw), max(1, ch)
        sx, sy = cw / rw, ch / rh
        out = []
        for d in w.descendants():
            try:
                if d.element_info.control_type == "Text" and d.window_text():
                    r = d.element_info.rectangle
                    raw_x = (r.left + r.right) / 2.0 - root.left
                    cy = ((r.top + r.bottom) / 2.0 - root.top) * sy
                    cx = _client_x(raw_x, rw, sx, cw)
                    out.append({
                        "text": d.window_text().replace("\n", ""),
                        "rel_y": int(round(cy)),
                        "client_x": int(round(cx)),
                        "client_y": int(round(cy)),
                        "rel_x_raw": int(round(raw_x)),
                    })
            except Exception:
                pass
        return out
    except Exception:
        return []


def read_panel() -> dict:
    import win32gui

    h = panel_hwnd()
    if not h:
        return fail("CASSrightWidget panel is not visible (open it with 'panel open' or the CASS menu)")
    nodes = uia_nodes()
    cats, content = [], []
    for n in nodes:
        if n["text"] in CATEGORY_ORDER:
            if n["text"] not in cats:
                cats.append(n["text"])
        elif n["text"] not in [c["text"] for c in content]:
            content.append({"text": n["text"], "rel_y": n["rel_y"]})
    return ok({
        "hwnd": h,
        "rect": win32gui.GetWindowRect(h),
        "categories_present": cats,
        "category_order": CATEGORY_ORDER,
        "content": [c["text"] for c in content],
        "content_nodes": content,
    })


def open_panel() -> dict:
    """Show the panel via its menu command if hidden, then read it."""
    from . import ui

    if panel_hwnd():
        return read_panel()
    r = ui.run_menu("地物绘制菜单", wait=0.6)
    if not r.get("ok"):
        return r
    time.sleep(0.6)
    res = read_panel()
    res["menu"] = r
    return res


def _client_size(h: int) -> tuple[int, int]:
    import win32gui

    r = win32gui.GetClientRect(h)
    return max(1, r[2]), max(1, r[3])


def select_category(name: str) -> dict:
    """Click a category on the right strip using its UIA-derived client position."""
    if name not in CATEGORY_ORDER:
        return fail(f"unknown category {name!r}; categories={CATEGORY_ORDER}")
    h = panel_hwnd()
    if not h:
        return fail("CASSrightWidget panel is not visible")
    cw, ch = _client_size(h)
    nodes = [n for n in uia_nodes() if n["text"] == name and n.get("client_x", -1) >= cw * 0.72]
    if nodes:
        node = nodes[-1]
        x, y = node["client_x"], node["client_y"]
    else:
        # fallback: proportional geometry of the 220x1100 reference layout
        idx = CATEGORY_ORDER.index(name)
        x = int(round(cw * STRIP_X / 220.0))
        y = int(round(ch * (STRIP_TOP + CAT_H // 2 + idx * CAT_H) / 1100.0))
    if not _post_click(x, y):
        return fail("CASSrightWidget panel is not visible")
    # Right after CASS start the panel can still be initialising or showing the
    # initial search view: poll for a real category result and retry the click.
    res = {}
    for _ in range(4):
        time.sleep(0.7)
        res = read_panel()
        content = set(res.get("content") or []) if res.get("ok") else set()
        if res.get("ok") and content and content != INITIAL_SEARCH_CONTENT:
            break
        if not _post_click(x, y):
            return fail("CASSrightWidget panel disappeared")
    if res.get("ok"):
        res["selected_category"] = name
        res["clicked"] = [x, y]
    return res


def _content_nodes():
    return [n for n in uia_nodes() if n["text"] not in CATEGORY_ORDER]


def _column_of(node, nodes) -> tuple[int, str]:
    """Two nodes sharing a rel_y are the two grid columns (left first)."""
    same = [n for n in nodes if abs(n["rel_y"] - node["rel_y"]) <= 2]
    if len(same) >= 2 and node in same:
        pos = same.index(node)
        return (COL_X[0] if pos == 0 else COL_X[1]), "grid"
    return SINGLE_ROW_X, "row"


def scroll_panel(delta: int = -120, steps: int = 1, x: int | None = None,
                 y: int | None = None, wait: float = 0.2) -> dict:
    """Scroll the visible panel content with focus-free WM_MOUSEWHEEL posts.

    UIA only exposes currently visible text nodes.  This helper lets an agent
    page through long categories without moving the cursor or activating the
    window.  The wheel message uses screen coordinates in lParam (Qt follows
    the message point rather than requiring the real cursor to be over it).
    """
    import win32gui

    h = panel_hwnd()
    if not h:
        return fail("CASSrightWidget panel is not visible")
    before = read_panel()
    cw, ch = _client_size(h)
    if x is None:
        x = max(1, int(cw * 0.45))
    if y is None:
        y = max(1, int(ch * 0.50))
    if not (0 <= int(x) < cw and 0 <= int(y) < ch):
        return fail(f"scroll point outside panel client area: ({x},{y}) in {cw}x{ch}")
    try:
        sx, sy = win32gui.ClientToScreen(h, (int(x), int(y)))
        lparam = ((int(sy) & 0xFFFF) << 16) | (int(sx) & 0xFFFF)
        wparam = (int(delta) & 0xFFFF) << 16
        for _ in range(max(1, int(steps))):
            win32gui.PostMessage(h, 0x020A, wparam, lparam)  # WM_MOUSEWHEEL
            time.sleep(max(0.05, float(wait)))
        time.sleep(max(0.15, float(wait)))
    except Exception as e:  # noqa: BLE001
        return fail(f"panel scroll failed: {type(e).__name__}: {e}")
    after = read_panel()
    if not after.get("ok"):
        return after
    before_nodes = before.get("content_nodes", []) if before.get("ok") else []
    after_nodes = after.get("content_nodes", [])
    before_y = {n.get("text"): n.get("rel_y") for n in before_nodes if n.get("text")}
    moved = any(before_y.get(n.get("text")) != n.get("rel_y")
                for n in after_nodes if n.get("text") in before_y and n.get("rel_y") is not None)
    after["scroll"] = {
        "delta": int(delta),
        "steps": max(1, int(steps)),
        "at": [int(x), int(y)],
        "moved": bool(moved),
        "before_nodes": before_nodes,
        "after_nodes": after_nodes,
    }
    return after


def qt_click(title: str | None = None, hwnd: int | None = None,
             text: str = "", index: int | None = None, wait: float = 0.4) -> dict:
    """Click a UIA control in any Qt child window using focus-free PostMessage."""
    res = qt_controls(title=title, hwnd=hwnd)
    if not res.get("ok"):
        return res
    controls = res.get("controls") or []
    hits = [c for c in controls if c.get("text") == text]
    if not hits:
        hits = [c for c in controls if c.get("text", "").startswith(text)] if text else []
    if not hits:
        return fail(f"control text {text!r} not found in Qt window",
                    window=res.get("window", {}).get("title"),
                    controls=[c.get("text") for c in controls[:40]])
    if index is not None:
        if index >= len(hits):
            return fail(f"index {index} out of range ({len(hits)} matches)",
                        matches=[c.get("text") for c in hits])
        target = hits[index]
    else:
        if len(hits) > 1:
            return fail(f"ambiguous control text {text!r}",
                        candidates=[c.get("text") for c in hits])
        target = hits[0]
    h = int(res["window"]["hwnd"])
    if not _post_click_window(h, target["client_x"], target["client_y"]):
        return fail("Qt window disappeared before click")
    time.sleep(max(0.05, float(wait)))
    after = qt_controls(title=title, hwnd=hwnd)
    return ok({
        "window": res.get("window"),
        "clicked": target.get("text"),
        "control_type": target.get("control_type"),
        "client_xy": [target.get("client_x"), target.get("client_y")],
        "after_control_count": after.get("control_count") if after.get("ok") else None,
    })


def click_text(name: str, index: int | None = None, wait: float = 0.6) -> dict:
    """Click a section header or item by its visible label (exact then prefix)."""
    nodes = _content_nodes()
    if not nodes:
        return fail("no content nodes in panel (select a category first)")
    key = name.replace("\n", "")
    hits = [n for n in nodes if n["text"] == key]
    if not hits:
        hits = [n for n in nodes if n["text"].startswith(key)]
    if not hits:
        hits = [n for n in nodes if key in n["text"]]
    if not hits:
        return fail(f"label {name!r} not found among visible panel texts", visible=[n["text"] for n in nodes[:40]])
    if index is not None:
        if index >= len(hits):
            return fail(f"index {index} out of range ({len(hits)} matches)", matches=[n["text"] for n in hits])
        node = hits[index]
    else:
        if len(hits) > 1:
            return fail(f"ambiguous label {name!r}", candidates=[n["text"] for n in hits])
        node = hits[0]
    h = panel_hwnd()
    cw, chh = _client_size(h) if h else (220, 1100)
    x = node.get("client_x")
    if x is None or not (0 <= x < cw):
        x, _ = _column_of(node, nodes)
        kind = "grid/row-fallback"
    else:
        kind = "uia-adaptive"
    y = node.get("client_y", node["rel_y"])
    if not _post_click(x, y):
        return fail("CASSrightWidget panel is not visible")
    time.sleep(wait)
    from . import ui

    p = ui.read_prompt(history_chars=200)
    return ok({"clicked": node["text"], "client_xy": [int(x), int(y)], "kind": kind,
               "prompt": p.get("active_prompt"), "idle": p.get("idle"),
               "dialogs": ui.list_dialogs()})
