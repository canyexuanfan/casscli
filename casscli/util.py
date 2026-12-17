# -*- coding: utf-8 -*-
"""Shared helpers: runtime paths, JSON output, locking, Windows process/window probes."""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Runtime, install and converter locations are supplied by environment variables.
# The runtime path is used for job files passed to CASS/LISP, so an ASCII path is
# recommended (set CADCLI_RUNTIME when the default directory contains non-ASCII
# characters).

import threading as _threading

_LOCK_LOCAL = _threading.local()


class CliError(RuntimeError):
    pass


def _program_files() -> Path:
    return Path(os.environ.get("ProgramFiles") or os.environ.get("ProgramW6432") or r"C:\Program Files")


def _default_runtime() -> str:
    return str(Path(tempfile.gettempdir()) / "casscli_rt")


def runtime_dir(create: bool = True) -> Path:
    p = Path(os.environ.get("CADCLI_RUNTIME") or _default_runtime())
    if create:
        for sub in ("inbox", "outbox", "work"):
            (p / sub).mkdir(parents=True, exist_ok=True)
    return p


def cass_home() -> Path:
    env = os.environ.get("CASS_HOME")
    if env:
        return Path(env)
    return _program_files() / "Cass10.1 For AutoCAD2016"


def oda_path() -> Path:
    env = os.environ.get("ODA_FILE_CONVERTER")
    if env:
        return Path(env)
    found = shutil.which("ODAFileConverter") or shutil.which("ODAFileConverter.exe")
    if found:
        return Path(found)
    return _program_files() / "ODA" / "ODAFileConverter" / "ODAFileConverter.exe"


def now_id() -> str:
    # Sortable id: timestamp + pid + counter
    return f"{time.time():016.6f}-{os.getpid()}"


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str, indent=2)


def emit(payload, as_json: bool = True) -> None:
    if as_json:
        print(dumps(payload))
        return
    # Human summary
    for k, v in payload.items():
        if isinstance(v, (dict, list)):
            print(f"{k}:")
            print(dumps(v))
        else:
            print(f"{k}: {v}")


def ok(payload=None) -> dict:
    base = {"ok": True}
    if payload:
        base.update(payload)
    return base


def fail(message: str, **extra) -> dict:
    base = {"ok": False, "error": message}
    base.update(extra)
    return base


@contextlib.contextmanager
def runtime_lock(timeout: float = 180.0, stale_after: float = 900.0):
    """Single-writer lock shared by every casscli live invocation.

    Re-entrant within one thread: a composite command such as `tfzs` holds the
    lock while calling live.info()/post helpers, which take the lock again.
    Without re-entrancy the process would wait on its own lock file.
    """
    import threading

    state = getattr(_LOCK_LOCAL, "state", None)
    if state is None:
        state = {"depth": 0, "lock": None}
        _LOCK_LOCAL.state = state
    if state["depth"] > 0:
        state["depth"] += 1
        try:
            yield state["lock"]
        finally:
            state["depth"] -= 1
        return

    lock = runtime_dir() / "lock"
    start = time.time()
    fd = None
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {time.time():.3f}".encode("ascii"))
            os.close(fd)
            fd = None
            break
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
                if age > stale_after:
                    lock.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            if time.time() - start > timeout:
                raise CliError(f"runtime lock is held: {lock}")
            time.sleep(0.2)
    state["depth"] = 1
    state["lock"] = lock
    try:
        yield lock
    finally:
        state["depth"] = 0
        state["lock"] = None
        if fd is not None:
            os.close(fd)
        with contextlib.suppress(FileNotFoundError):
            lock.unlink()


def run_cmd(args, timeout: float = 30.0, cwd: str | None = None):
    cp = subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=cwd,
        encoding="utf-8",
        errors="replace",
    )
    return cp


def acad_processes():
    """Return [(pid, exe_path)] for acad.exe processes (read-only probe)."""
    try:
        cp = run_cmd(["tasklist", "/fi", "IMAGENAME eq acad.exe", "/fo", "csv", "/nh"], timeout=15)
    except Exception:
        return []
    out = []
    for line in cp.stdout.splitlines():
        parts = [x.strip().strip('"') for x in line.split('","')]
        if parts and parts[0].lower() == "acad.exe" and len(parts) > 1 and parts[1].isdigit():
            out.append(int(parts[1]))
    return out


def acad_windows():
    """Return visible top-level windows belonging to acad.exe: [{hwnd,title,pid}]."""
    if os.name != "nt":
        return []
    import win32gui
    import win32process

    pids = set(acad_processes())
    wins = []

    def _cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return
            title = win32gui.GetWindowText(hwnd)
            if not title:
                return
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid in pids:
                wins.append({"hwnd": int(hwnd), "title": title, "pid": int(pid)})
        except Exception:
            pass

    win32gui.EnumWindows(_cb, None)
    wins.sort(key=lambda w: ("cass" not in w["title"].lower(), w["title"]))
    return wins


def file_sha256(path: Path, limit_mb: int = 64) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()
