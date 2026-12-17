# -*- coding: utf-8 -*-
"""Topographic data import via CASS's own commands (native point symbols).

Verified CASS 10.1 flows (menu macros from ACAD.cuix):
  展高程点        -> zhkzd;1;   -> dialog 输入坐标数据文件名 (choose .dat)
                                   -> prompt 注记高程点的距离(米)<直接回车全部注记>
  展野外测点点号  -> zhdm;2;    -> dialog 输入坐标数据文件名 -> draws POINT+TEXT on ZDH
  展野外测点代码  -> zhdm;3;
  展野外测点点位  -> zhdm;4;

The .dat is copied to an ASCII staging path first so the file dialog never has
to deal with non-ASCII paths.  The result keeps CASS-native semantics (block
inserts on GCD with elevation as Z, point+text on ZDH) unlike entmake POINT.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from . import live, ui
from .util import CliError, fail, ok, runtime_dir, runtime_lock

LABEL_MENUS = {
    "number": "展野外测点点号",
    "code": "展野外测点代码",
    "position": "展野外测点点位",
}


def _stage_dat(dat: str) -> Path:
    src = Path(dat).expanduser().resolve()
    if not src.is_file():
        raise CliError(f"dat file not found: {src}")
    d = runtime_dir() / "work" / f"topo-{int(time.time() * 1000)}"
    d.mkdir(parents=True, exist_ok=True)
    dst = d / "points.dat"
    shutil.copy2(src, dst)
    return dst


def _dialog_texts(dlg: dict | None) -> list[str]:
    if not dlg:
        return []
    try:
        return [c["text"] for c in ui.controls(dlg["handle"]) if c.get("text")]
    except Exception:
        return []


def import_points(kind: str, dat: str, distance: float | None = None,
                  timeout: float = 120.0) -> dict:
    """kind = 'elevation' (展高程点) or 'number'|'code'|'position' (展点点号/代码/点位)."""
    if kind == "elevation":
        menu_name = "展高程点"
    elif kind in LABEL_MENUS:
        menu_name = LABEL_MENUS[kind]
    else:
        raise CliError(f"unknown topo import kind: {kind}")

    staged = _stage_dat(dat)
    with runtime_lock():
        try:
            live.clear_command()
        except Exception as e:  # noqa: BLE001
            return fail(f"cannot reach CASS window: {e}")
        # dismiss stale dialogs
        old = ui.find_dialog(timeout=0.3)
        if old:
            return fail(f"a dialog is already open: {old['title']}")
        try:
            before = live.info(timeout=15.0)
        except Exception:
            before = {}
        e0 = before.get("entities")

        r = ui.run_menu(menu_name, wait=0.5)
        if not r.get("ok"):
            return fail(f"menu failed: {r.get('error')}", menu=r)
        dlg = ui.find_dialog(title="输入坐标数据文件名", timeout=10.0)
        if not dlg:
            return fail("file dialog '输入坐标数据文件名' did not appear",
                        prompt=ui.read_prompt(history_chars=300).get("active_prompt"))
        try:
            ui.fill_dialog(dlg["handle"], fields={"文件名": str(staged)})
            ui.click_button(dlg["handle"], "打开")
        except Exception as e:  # noqa: BLE001
            ui.click_button(dlg["handle"], "取消") if ui.find_dialog(timeout=0.2) else None
            return fail(f"file dialog failed: {e}")

        # Wait for the command prompt after the file dialog closes.
        deadline = time.time() + 20.0
        answered = []
        while time.time() < deadline:
            time.sleep(0.35)
            d = ui.find_dialog(timeout=0.1)
            if d:
                # A message box (e.g. bad dat) can appear instead of the prompt.
                txts = _dialog_texts(d)
                if "输入坐标数据文件名" not in d["title"]:
                    try:
                        ui.click_button(d["handle"], "确定")
                    except Exception:
                        try:
                            ui.click_button(d["handle"], "是")
                        except Exception:
                            pass
                    return fail(f"CASS message dialog: {d['title']}", texts=txts[:10])
                continue
            p = ui.read_prompt(history_chars=200)
            ap = p.get("active_prompt", "")
            if not p.get("ok"):
                continue
            if p.get("idle"):
                break
            # 展高程点: 注记高程点的距离(米)<直接回车全部注记>
            if ("注记" in ap and ("距离" in ap or "高程" in ap)) or "距离" in ap:
                ans = "" if distance is None else f"{float(distance):g}"
                live.post_raw(ans)
                answered.append({"prompt": ap, "answer": ans})
                time.sleep(0.6)
                continue
            # Unknown prompt: accept the default once to keep the flow going.
            live.post_raw("")
            answered.append({"prompt": ap, "answer": "(enter)"})
            time.sleep(0.5)

        idle = ui.wait_idle(timeout=timeout)
        after = live.info(timeout=20.0)
        added = None
        if isinstance(e0, int) and isinstance(after.get("entities"), int):
            added = after["entities"] - e0
        return ok({
            "kind": kind, "menu": menu_name, "dat": str(staged),
            "answered": answered, "entities_before": e0,
            "entities_after": after.get("entities"), "added": added,
            "idle": idle.get("ok"),
        })
