# -*- coding: utf-8 -*-
"""CASS session lifecycle: start/stop/status/ensure so agents never touch the GUI.

start: launches acad.exe with the Cass10.1 profile (no user interaction), dismisses
       CASS's startup recovery dialog if it appears, waits until the focus-free
       LISP bridge answers ping.
stop : closes all documents without saving and quits via COM (optionally force
       kills only the pid recorded by this CLI if Quit is blocked).
ensure: reuse a healthy running session, otherwise start one.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import time
from pathlib import Path

from . import desktop, live, ui
from .util import (CliError, acad_processes, acad_windows, cass_home, fail, ok,
                   runtime_dir, runtime_lock)

PROFILE = "Cass10.1"
DWT = "acadiso.dwt"
DIALOG_KEYS = ("图形修复", "Drawing Recovery", "恢复", "Recovery")


def _session_file() -> Path:
    return runtime_dir() / "session.json"


def _acad_exe() -> Path:
    env = os.environ.get("ACAD_EXE")
    if env and Path(env).is_file():
        return Path(env)
    candidates = [
        cass_home().parent / "AutoCAD 2016" / "acad.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Autodesk" / "AutoCAD 2016" / "acad.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    raise CliError("acad.exe not found (set ACAD_EXE)")


def _dismiss_startup_dialogs() -> list[str]:
    closed = []
    try:
        dialogs = ui.list_dialogs()
    except Exception:
        return closed
    for d in dialogs:
        title = d.get("title", "")
        if any(k in title for k in DIALOG_KEYS):
            try:
                import win32gui

                win32gui.PostMessage(d["handle"], 0x0010, 0, 0)  # WM_CLOSE
                closed.append(title)
            except Exception:
                pass
        elif title in ("AutoCAD 消息", "AutoCAD Message"):
            # e.g. "Express Tools - Unable to load acetauto.lsp/fas" appears on
            # some starts and blocks the command line; acknowledge it.
            for key in ("确定", "是", "OK", "Yes"):
                try:
                    ui.click_button(d["handle"], key)
                    closed.append(title)
                    break
                except Exception:
                    continue
    return closed


def heal(dismiss: bool = False) -> dict:
    """Report blocking dialogs; with dismiss=True acknowledge safe ones and recheck ping."""
    dialogs = ui.list_dialogs()
    dismissed = []
    if dismiss:
        dismissed = _dismiss_startup_dialogs()
        time.sleep(0.6)
        dialogs = ui.list_dialogs()
    return ok({"dialogs": dialogs, "dismissed": sorted(set(dismissed)),
               "ping_ok": _console_ping(timeout=5.0) if acad_processes() else False})


def _console_ping(timeout: float = 6.0) -> bool:
    try:
        r = live.ping(timeout=timeout)
        return bool(r.get("ok"))
    except Exception:
        return False


def start(timeout: float = 150.0, mode: str = "desktop") -> dict:
    if mode not in ("desktop", "isolated"):
        return fail("session mode must be desktop or isolated")
    pids = acad_processes()
    if pids:
        st = status()
        if st.get("ping_ok"):
            return ok({"started": False, "already_running": True, "pids": pids,
                       "mode": st.get("session_mode", "desktop"),
                       "desktop": st.get("desktop")})
        # running but not ready: wait/dismiss dialogs, then report
        return _wait_ready(timeout, launched=False)

    exe = _acad_exe()
    args = [str(exe), "/p", PROFILE, "/nologo", DWT]
    pid = None
    desktop_name = None
    if mode == "isolated":
        # Launch acad.exe on a dedicated window-station desktop so the CASS
        # window never appears on the interactive Default desktop.  The child
        # inherits the caller's desktop at CreateProcess time, so this process
        # must switch its own thread desktop and pass lpDesktop explicitly.
        created = desktop.create_desktop()
        if not created.get("ok"):
            return fail(created.get("error") or "failed to create isolated desktop")
        desktop_name = created["desktop"]
        switched = desktop.set_current_handle(created["handle"])
        if not switched.get("ok"):
            return fail(switched.get("error") or "failed to switch to isolated desktop")
        import win32process

        si = win32process.STARTUPINFO()
        si.lpDesktop = "winsta0\\" + desktop_name
        cmdline = subprocess.list2cmdline(args)
        try:
            hp, ht, pid, _tid = win32process.CreateProcess(
                None, cmdline, None, None, False, 0, None, str(exe.parent), si
            )
            desktop.save(desktop_name, pid)
        except Exception as e:  # noqa: BLE001
            desktop.clear()
            return fail(f"failed to launch acad.exe on isolated desktop: {type(e).__name__}: {e}")
        finally:
            with contextlib.suppress(Exception):
                import win32api

                if "hp" in locals():
                    win32api.CloseHandle(hp)
                if "ht" in locals():
                    win32api.CloseHandle(ht)
    else:
        proc = subprocess.Popen(args, cwd=str(exe.parent))
        pid = proc.pid
    try:
        runtime_dir().mkdir(parents=True, exist_ok=True)
        _session_file().write_text(json.dumps({
            "pid": pid, "exe": str(exe), "started_at": time.time(),
            "args": args, "mode": mode, "desktop": desktop_name,
        }), encoding="utf-8")
    except OSError:
        pass
    res = _wait_ready(timeout, launched=True)
    res["spawned_pid"] = pid
    res["mode"] = mode
    if desktop_name:
        res["desktop"] = desktop_name
    return res


def _wait_ready(timeout: float, launched: bool) -> dict:
    t0 = time.time()
    closed_all = []
    last_wins = []
    while time.time() - t0 < timeout:
        closed = _dismiss_startup_dialogs()
        closed_all.extend(closed)
        wins = acad_windows()
        last_wins = wins
        ready_title = [w for w in wins if "CASS" in w.get("title", "")]
        if ready_title:
            if _console_ping(timeout=6.0):
                # let CASS finish initialising its side panels / UIA tree
                time.sleep(1.5)
                _console_ping(timeout=6.0)
                return ok({"started": launched, "ready": True, "seconds": round(time.time() - t0, 1),
                           "windows": wins, "dismissed_dialogs": sorted(set(closed_all)),
                           "pids": acad_processes()})
        time.sleep(2.0)
    return fail(f"CASS not ready within {timeout:.0f}s", pids=acad_processes(),
                windows=last_wins, dismissed_dialogs=sorted(set(closed_all)))


def status() -> dict:
    pids = acad_processes()
    wins = acad_windows()
    info = {"ok": True, "running": bool(pids), "pids": pids, "windows": wins,
            "window_desktop": desktop.current_desktop_name()}
    try:
        rec = json.loads(_session_file().read_text(encoding="utf-8"))
        info["session_mode"] = rec.get("mode", "desktop")
        info["desktop"] = rec.get("desktop")
    except Exception:
        info["session_mode"] = "desktop"
        info["desktop"] = None
    if not pids and desktop.saved_name():
        desktop.clear()
    com_doc = None
    prog = None
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        for p in ("AutoCAD.Application.20", "AutoCAD.Application"):
            try:
                app = win32com.client.GetActiveObject(p)
                com_doc = app.ActiveDocument.Name
                prog = p
                break
            except Exception:
                pass
    except Exception:
        pass
    info["com_attached"] = bool(com_doc)
    info["progid"] = prog
    info["active_doc"] = com_doc
    info["ping_ok"] = _console_ping(timeout=5.0) if pids else False
    info["queue_pending"] = (runtime_dir() / "inbox" / "current.lsp").exists()
    return info


def ensure(timeout: float = 150.0, mode: str = "desktop") -> dict:
    st = status()
    if st.get("ping_ok"):
        return ok({"ensured": True, "started": False, "status": st})
    if not st.get("running"):
        r = start(timeout=timeout, mode=mode)
        if r.get("ok"):
            r["ensured"] = True
        return r
    # running but not answering: dismiss dialogs and wait
    for _ in range(10):
        _dismiss_startup_dialogs()
        if _console_ping(timeout=4.0):
            return ok({"ensured": True, "started": False, "status": status()})
        time.sleep(1.5)
    return fail("CASS is running but the LISP bridge does not answer; a modal dialog or a busy command may be blocking it",
                status=status())


def stop(timeout: float = 30.0, force: bool = False) -> dict:
    pids = acad_processes()
    if not pids:
        desktop.clear()
        return ok({"running": False, "stopped": False})
    cleared = 0
    try:
        with runtime_lock(timeout=20):
            try:
                live.clear_command()
                time.sleep(0.4)
            except Exception:
                pass
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            app = None
            for p in ("AutoCAD.Application.20", "AutoCAD.Application"):
                try:
                    app = win32com.client.GetActiveObject(p)
                    break
                except Exception:
                    pass
            if app is not None:
                for _ in range(20):
                    try:
                        if app.Documents.Count == 0:
                            break
                        app.ActiveDocument.Close(False)
                        cleared += 1
                        time.sleep(0.3)
                    except Exception:
                        break
                try:
                    app.Quit()
                except Exception:
                    pass
    except Exception as e:  # noqa: BLE001
        cleared_msg = str(e)
    else:
        cleared_msg = None
    t0 = time.time()
    while time.time() - t0 < timeout and acad_processes():
        time.sleep(0.5)
    remaining = acad_processes()
    if remaining and force:
        # only the pid recorded by our start (never unrelated acad instances)
        try:
            rec = json.loads(_session_file().read_text(encoding="utf-8"))
            rec_pid = int(rec.get("pid", -1))
        except Exception:
            rec_pid = -1
        if rec_pid in remaining:
            subprocess.run(["taskkill", "/PID", str(rec_pid), "/F"], capture_output=True)
            time.sleep(1.0)
            remaining = acad_processes()
    result = ok({"stopped": not remaining, "remaining_pids": remaining, "closed_docs": cleared})
    if cleared_msg:
        result["com_note"] = cleared_msg
    if remaining:
        result["ok"] = False
        result["error"] = "acad.exe still running (Quit blocked?); pass --force to kill only the pid started by this CLI"
    else:
        desktop.clear()
    return result
