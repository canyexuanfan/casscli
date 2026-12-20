# -*- coding: utf-8 -*-
"""Generic GUI-to-agent layer for CASS / AutoCAD.

Two reverse-engineered surfaces make *any* dialog/menu flow operable:
  * command-line prompt: read the active prompt from the CASS "CLI Palette"
    (Qt window -> UI Automation Document/Text children), answer with WM_CHAR
  * modal dialogs (#32770): enumerate controls via Win32, set edits by their
    adjacent Static label, toggle checkboxes/radios, click buttons via
    SendMessageW (BM_CLICK) with Unicode buffers

Nothing here uses screen coordinates, focus changes or global keyboard input.
"""
from __future__ import annotations

import ctypes
import time

from . import catalog, live
from .util import CliError, acad_processes, fail, ok, runtime_lock

_U = ctypes.windll.user32
_WM_SETTEXT = 0x000C
_WM_GETTEXT = 0x000D
_WM_GETTEXTLENGTH = 0x000E
_BM_CLICK = 0x00F5
_BM_GETCHECK = 0x00F0
_BM_SETCHECK = 0x00F1


# ---------------------------------------------------------------- Win32 text
def get_text(h: int) -> str:
    n = _U.SendMessageW(h, _WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(int(n) + 2)
    _U.SendMessageW(h, _WM_GETTEXT, int(n) + 1, buf)
    return buf.value


def set_text(h: int, text: str) -> None:
    _U.SendMessageW(h, _WM_SETTEXT, 0, ctypes.c_wchar_p(str(text)))


def norm(s: str) -> str:
    return (s or "").replace("：", ":").replace(" ", "").replace("\n", "").replace("\r", "").strip()


# ---------------------------------------------------------------- CLI Palette (UIA)
def _palette_hwnd() -> int | None:
    import win32gui

    hwnd = live._cass_hwnd()
    out = []

    def cb(h, _):
        try:
            if win32gui.IsWindowVisible(h) and win32gui.GetClassName(h).startswith("HwndWrapper"):
                par = win32gui.GetParent(h)
                if par and win32gui.GetWindowText(par) == "CLI Palette":
                    out.append(int(h))
        except Exception:
            pass
        return True

    win32gui.EnumChildWindows(hwnd, cb, None)
    return out[0] if out else None


def read_prompt(history_chars: int = 1500) -> dict:
    """Active command-line prompt + idle flag + command history tail."""
    h = _palette_hwnd()
    if not h:
        return {"ok": False, "error": "CLI Palette window not found",
                "prompt": "", "active_prompt": "", "idle": False, "history_tail": ""}
    try:
        from pywinauto import Desktop

        w = Desktop(backend="uia").window(handle=h)
        texts, doc = [], ""
        for d in w.descendants():
            ct = d.element_info.control_type
            if ct == "Text":
                t = d.window_text()
                if t:
                    texts.append(t)
            elif ct == "Document":
                doc = d.window_text()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"UIA read failed: {e}", "prompt": "", "active_prompt": "",
                "idle": False, "history_tail": ""}
    prompt = "".join(texts)
    active = prompt.replace("键入命令", "").strip()
    # idle palette shows only prompt brackets / colon (e.g. "[]" or "命令:")
    import re as _re
    core = _re.sub(r"[\[\]<>:\s]", "", active)
    idle = core in ("", "命令")
    return {"ok": True, "prompt": prompt, "active_prompt": active, "idle": bool(idle),
            "history_tail": doc[-history_chars:]}


def wait_idle(timeout: float = 30.0) -> dict:
    """Wait until the CLI Palette shows the idle prompt and no modal dialog is open."""
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        last = read_prompt(history_chars=300)
        dialogs = list_dialogs()
        if last.get("idle") and not dialogs:
            return ok({"idle": True, "seconds": round(time.time() - t0, 2), "prompt": last.get("prompt")})
        time.sleep(0.25)
    return fail(f"not idle within {timeout:.0f}s", prompt=last.get("prompt") if last else None)


# ---------------------------------------------------------------- modal dialogs
def list_dialogs() -> list[dict]:
    import win32gui
    import win32process

    pids = set(acad_processes())
    out: list[dict] = []

    def cb(h, _):
        try:
            if win32gui.IsWindowVisible(h) and win32gui.GetClassName(h) == "#32770":
                _, pid = win32process.GetWindowThreadProcessId(h)
                if pid in pids:
                    out.append({"handle": int(h), "title": get_text(h)})
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, None)
    return out


def find_dialog(title: str | None = None, handle: int | None = None,
                timeout: float = 0.0) -> dict | None:
    t0 = time.time()
    while True:
        dialogs = list_dialogs()
        for d in dialogs:
            if handle is not None and d["handle"] != int(handle):
                continue
            if title is not None and title not in d["title"]:
                continue
            return d
        if time.time() - t0 >= timeout:
            return None
        time.sleep(0.25)


def controls(hwnd: int) -> list[dict]:
    """Enumerate child controls; for Edits compute a label from the nearest Static."""
    import win32gui

    raw = []

    def cb(h, _):
        try:
            raw.append({
                "handle": int(h), "cls": win32gui.GetClassName(h),
                "text": get_text(h), "rect": tuple(int(v) for v in win32gui.GetWindowRect(h)),
            })
        except Exception:
            pass
        return True

    win32gui.EnumChildWindows(hwnd, cb, None)

    def center(r):
        return ((r[0] + r[2]) / 2.0, (r[1] + r[3]) / 2.0)

    statics = [c for c in raw if c["cls"] == "Static"]
    out = []
    for i, c in enumerate(raw):
        c = dict(c)
        c["index"] = i
        cx, cy = center(c["rect"])
        if c["cls"] == "Edit":
            best, bestd = None, 1e18
            for s in statics:
                sx, sy = center(s["rect"])
                # same row, to the left
                if abs(sy - cy) <= 22 and sx < cx:
                    d = (cx - sx) ** 2 + (cy - sy) ** 2
                    if d < bestd:
                        bestd, best = d, s["text"]
            if best is None:
                # label directly above the edit
                for s in statics:
                    sx, sy = center(s["rect"])
                    if sy < cy and cy - sy <= 45 and abs(sx - cx) <= 60:
                        d = (cx - sx) ** 2 + (cy - sy) ** 2
                        if d < bestd:
                            bestd, best = d, s["text"]
            c["label"] = (best or "").strip()
        elif c["cls"] == "Button":
            c["label"] = c["text"].strip()
            try:
                c["checked"] = int(_U.SendMessageW(c["handle"], _BM_GETCHECK, 0, 0))
            except Exception:
                c["checked"] = None
        out.append(c)
    return out


def _resolve_dialog(title: str | None = None, handle: int | None = None) -> int:
    d = find_dialog(title=title, handle=handle, timeout=1.5)
    if not d:
        raise CliError(f"dialog not found (title={title!r}, handle={handle})")
    return int(d["handle"])


def _find_edit(elist, label: str):
    key = norm(label)
    for c in elist:
        if c["cls"] == "Edit" and norm(c.get("label", "")) == key:
            return c
    for c in elist:
        if c["cls"] == "Edit" and key and key in norm(c.get("label", "")):
            return c
    # The 图名 (title) edit has no Static label; it is the first Edit in the dialog.
    if key in ("图名", "标题", "title", "name"):
        for c in elist:
            if c["cls"] == "Edit":
                return c
    return None


def _find_button(elist, label: str):
    key = norm(label)
    for c in elist:
        if c["cls"] == "Button" and norm(c["text"]) == key:
            return c
    for c in elist:
        if c["cls"] == "Button" and key and key in norm(c["text"]):
            return c
    return None


def _same_value(want: str, got: str) -> bool:
    if want == got:
        return True
    try:
        return abs(float(want) - float(got)) < 1e-6
    except (TypeError, ValueError):
        return False


def fill_dialog(hwnd: int, fields: dict | None = None, checks: dict | None = None,
                radios: list[str] | None = None) -> dict:
    """Fill Edits by label, set checkboxes/radios by button text, verify each."""
    elist = controls(hwnd)
    done = []
    for label, want in (fields or {}).items():
        ed = _find_edit(elist, label)
        if not ed:
            raise CliError(f"edit not found for label {label!r}; labels="
                           f"{[c.get('label') for c in elist if c['cls']=='Edit']}")
        want_s = str(want)
        for _ in range(3):
            set_text(ed["handle"], want_s)
            time.sleep(0.15)
            if _same_value(want_s, get_text(ed["handle"])):
                break
        else:
            raise CliError(f"field {label!r} did not accept value {want_s!r} "
                           f"(got {get_text(ed['handle'])!r})")
        done.append({"field": label, "value": want_s, "handle": ed["handle"]})
    for label, want in (checks or {}).items():
        b = _find_button(elist, label)
        if not b:
            raise CliError(f"button/checkbox not found: {label!r}")
        want_i = 1 if want else 0
        cur = int(_U.SendMessageW(b["handle"], _BM_GETCHECK, 0, 0))
        if cur != want_i:
            _U.SendMessageW(b["handle"], _BM_CLICK, 0, 0)
            time.sleep(0.15)
            cur = int(_U.SendMessageW(b["handle"], _BM_GETCHECK, 0, 0))
        if cur != want_i:
            raise CliError(f"checkbox {label!r} state is {cur}, wanted {want_i}")
        done.append({"check": label, "state": cur})
    for label in (radios or []):
        b = _find_button(elist, label)
        if not b:
            raise CliError(f"radio not found: {label!r}")
        if int(_U.SendMessageW(b["handle"], _BM_GETCHECK, 0, 0)) != 1:
            _U.SendMessageW(b["handle"], _BM_CLICK, 0, 0)
            time.sleep(0.15)
        cur = int(_U.SendMessageW(b["handle"], _BM_GETCHECK, 0, 0))
        if cur != 1:
            raise CliError(f"radio {label!r} was not selected")
        done.append({"radio": label})
    return {"applied": done}


def click_button(hwnd: int, label: str) -> dict:
    elist = controls(hwnd)
    b = _find_button(elist, label)
    if not b:
        raise CliError(f"button not found: {label!r}; buttons="
                       f"{[c['text'] for c in elist if c['cls']=='Button']}")
    _U.SendMessageW(b["handle"], _BM_CLICK, 0, 0)
    return ok({"clicked": b["text"], "handle": b["handle"]})


# ---------------------------------------------------------------- menu execution
def _post_tokens(tokens: list[str], gap: float = 0.45) -> None:
    live._post_expression(tokens[0])
    time.sleep(gap)
    for t in tokens[1:]:
        live.post_raw(t)
        time.sleep(gap)


def run_menu(name: str, wait: float = 0.5) -> dict:
    entries = catalog.resolve(name)
    if not entries:
        return fail(f"no menu macro matches {name!r}")
    key = norm(name)
    exact = [e for e in entries if norm(e["name"]) == key]
    if len(entries) > 1 and not exact:
        return fail(f"ambiguous menu name {name!r}", candidates=[e["name"] for e in entries[:15]])
    e = exact[0] if exact else entries[0]
    if e["kind"] == "simple":
        with runtime_lock():
            live._post_expression(e["command"])
            time.sleep(wait)
        return ok({"name": e["name"], "kind": e["kind"], "command": e["command"], "sent": [e["command"]]})
    if e["kind"] == "semi":
        with runtime_lock():
            _post_tokens(e["tokens"])
            time.sleep(wait)
        return ok({"name": e["name"], "kind": e["kind"], "command": e["command"], "sent": e["tokens"]})
    return fail(f"menu macro kind '{e['kind']}' uses Diesel/control syntax; "
                f"drive it with command/answer steps or reproduce its command manually",
                name=e["name"], kind=e["kind"], raw=e["raw"])


# ---------------------------------------------------------------- declarative flow runner
def drive(steps: list[dict], default_timeout: float = 30.0) -> dict:
    """Run a list of GUI-automation steps (JSON-friendly)."""
    if not isinstance(steps, list):
        return fail("drive expects a JSON array of steps")
    log = []
    state: dict = {"dialog": None, "title": None}
    ok_all = True
    with runtime_lock():
        for i, st in enumerate(steps):
            op = st.get("do")
            entry = {"i": i, "do": op, "ok": True}
            try:
                if op in ("command", "run"):
                    live._post_expression(str(st["text"]))
                    time.sleep(float(st.get("wait", 0.4)))
                    entry["text"] = st["text"]
                elif op == "answer":
                    live.post_raw(str(st.get("text", "")))
                    time.sleep(float(st.get("wait", 0.3)))
                    entry["text"] = st.get("text", "")
                elif op == "clear":
                    live.clear_command()
                elif op == "sleep":
                    time.sleep(float(st.get("seconds", 1.0)))
                elif op == "wait_dialog":
                    d = find_dialog(title=st.get("title"), timeout=float(st.get("timeout", 10)))
                    if not d:
                        raise CliError(f"dialog not found: {st.get('title')!r}")
                    state["dialog"], state["title"] = d["handle"], d["title"]
                    entry.update(d)
                elif op in ("dialog_fill", "dialog_click", "dialog_cancel"):
                    hwnd = state.get("dialog")
                    if st.get("title") or st.get("handle"):
                        hwnd = _resolve_dialog(st.get("title"), st.get("handle"))
                        state["dialog"] = hwnd
                    if not hwnd:
                        raise CliError("no dialog selected; use wait_dialog first")
                    if op == "dialog_fill":
                        entry["result"] = fill_dialog(hwnd, st.get("fields"), st.get("checks"), st.get("radios"))
                    elif op == "dialog_click":
                        entry["result"] = click_button(hwnd, st.get("button", "确认"))
                        time.sleep(float(st.get("wait", 0.5)))
                    else:
                        entry["result"] = click_button(hwnd, st.get("button", "取消"))
                        time.sleep(float(st.get("wait", 0.5)))
                elif op == "wait_idle":
                    r = wait_idle(timeout=float(st.get("timeout", default_timeout)))
                    if not r.get("ok"):
                        raise CliError(r.get("error", "wait_idle failed"))
                    entry["result"] = r
                elif op == "prompt":
                    p = read_prompt()
                    entry["result"] = p
                    if not p.get("ok"):
                        raise CliError(p.get("error", "prompt read failed"))
                    if not p.get("idle") and state.get("dialog") is None:
                        raise CliError(f"command still active; prompt={p.get('active_prompt')!r}")
                elif op == "menu":
                    entry["result"] = run_menu(str(st["name"]))
                    if not entry["result"].get("ok"):
                        raise CliError(entry["result"].get("error", "menu failed"))
                elif op == "panel_category":
                    from . import panel as _panel

                    r = _panel.select_category(str(st["name"]))
                    if not r.get("ok"):
                        raise CliError(r.get("error", "panel_category failed"))
                    entry["result"] = r
                elif op == "panel_click":
                    from . import panel as _panel

                    r = _panel.click_text(str(st["name"]), index=st.get("index"),
                                          wait=float(st.get("wait", 0.6)))
                    if not r.get("ok"):
                        raise CliError(r.get("error", "panel_click failed"))
                    entry["result"] = r
                elif op == "panel_scroll":
                    from . import panel as _panel

                    r = _panel.scroll_panel(delta=int(st.get("delta", -120)),
                                            steps=int(st.get("steps", 1)),
                                            x=st.get("x"), y=st.get("y"),
                                            wait=float(st.get("wait", 0.2)))
                    if not r.get("ok"):
                        raise CliError(r.get("error", "panel_scroll failed"))
                    entry["result"] = r
                elif op == "shot":
                    entry["result"] = live.screenshot(str(st["out"]),
                                                      zoom_extents=bool(st.get("zoom_extents", True)),
                                                      viewport=bool(st.get("viewport", False)))
                    if not entry["result"].get("ok"):
                        raise CliError(entry["result"].get("error", "shot failed"))
                else:
                    raise CliError(f"unknown drive op: {op!r}")
            except Exception as e:  # noqa: BLE001
                entry["ok"] = False
                entry["error"] = str(e)
                log.append(entry)
                ok_all = False
                break
            log.append(entry)
    return ok({"steps": log}) if ok_all else fail("drive stopped at a failed step", steps=log)
