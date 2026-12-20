# -*- coding: utf-8 -*-
"""Optional isolated Windows desktop support for CASS sessions.

The desktop is still a normal Windows GUI desktop; it is simply a dedicated
window station desktop rather than the interactive Default desktop.  A CLI
process that wants to drive CASS on it must set its own thread desktop before
enumerating windows or using UIA.
"""
from __future__ import annotations

import ctypes
import json
import time
from pathlib import Path

from .util import runtime_dir

DESKTOP_ALL_ACCESS = 0x000F01FF
UOI_NAME = 2

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32
_open_handles: list[int] = []


def _desktop_state_file() -> Path:
    return runtime_dir() / "isolated_desktop.json"


def current_desktop_name() -> str | None:
    handle = _user32.GetThreadDesktop(_kernel32.GetCurrentThreadId())
    if not handle:
        return None
    buf = ctypes.create_unicode_buffer(256)
    if _user32.GetUserObjectInformationW(handle, UOI_NAME, buf, ctypes.sizeof(buf), None):
        return buf.value
    return None


def _open_desktop_handle(name: str) -> int:
    handle = int(_user32.OpenDesktopW(name, 0, False, DESKTOP_ALL_ACCESS))
    if handle:
        _open_handles.append(handle)
    return handle


def set_thread_desktop(name: str) -> dict:
    handle = _open_desktop_handle(name)
    if not handle:
        return {"ok": False, "error": f"OpenDesktopW failed for {name}", "desktop": name}
    ok = bool(_user32.SetThreadDesktop(handle))
    return {"ok": ok, "desktop": name, "current": current_desktop_name(),
            "error": None if ok else f"SetThreadDesktop failed for {name}"}


def create_desktop(name: str | None = None) -> dict:
    name = name or f"CASSISO_{time.time_ns()}"
    handle = int(_user32.CreateDesktopW(name, None, None, 0, DESKTOP_ALL_ACCESS, None))
    if not handle:
        return {"ok": False, "error": f"CreateDesktopW failed for {name}", "desktop": name}
    return {"ok": True, "desktop": name, "handle": handle}


def set_current_handle(handle: int) -> dict:
    ok = bool(_user32.SetThreadDesktop(int(handle)))
    return {"ok": ok, "error": None if ok else "SetThreadDesktop failed for created handle"}


def save(name: str, pid: int | None = None) -> None:
    path = _desktop_state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"desktop": name, "pid": pid}, ensure_ascii=False, indent=2),
                    encoding="utf-8")


def saved_name() -> str | None:
    try:
        rec = json.loads(_desktop_state_file().read_text(encoding="utf-8"))
        value = rec.get("desktop")
        return str(value) if value else None
    except Exception:
        return None


def clear() -> None:
    try:
        _desktop_state_file().unlink()
    except FileNotFoundError:
        pass


def activate_saved() -> dict:
    name = saved_name()
    if not name:
        return {"ok": True, "active": False, "desktop": current_desktop_name()}
    from .util import acad_processes
    if not acad_processes():
        clear()
        return {"ok": True, "active": False, "desktop": current_desktop_name(),
                "stale_cleared": True}
    res = set_thread_desktop(name)
    res["active"] = bool(res.get("ok"))
    return res
