# -*- coding: utf-8 -*-
"""Entity authoring + inspection on the live CASS drawing.

* draw  : line / polyline / point / text / circle / arc / rect / insert (entmake)
* layer : list / new / set (AutoLISP table + -LAYER)
* entities : list selected entities (handle, type, layer, compact geometry)
* erase : erase selection
* feature : CASS feature-code catalog parsed from system/WORK.def (no CASS needed)

All live jobs are plain AutoLISP executed through the focus-free LSP job queue
(live.run_job); failures come back as (nil "message") sentinels, never via a
non-existent AutoLISP `error` function.
"""
from __future__ import annotations

import math
import os
from pathlib import Path

from . import live
from .util import CliError, cass_home, fail, ok


# ---------------------------------------------------------------- helpers
def _paren_balance(s: str) -> tuple[int, int]:
    d = mn = 0
    ins = False
    esc = False
    for ch in s:
        if ins:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                ins = False
            continue
        if ch == '"':
            ins = True
        elif ch == "(":
            d += 1
        elif ch == ")":
            d -= 1
            mn = min(mn, d)
    return d, mn


def _lstr(s: str) -> str:
    return '"' + str(s).replace("\\", "/").replace('"', '\\"') + '"'


def _num(x) -> str:
    return f"{float(x):.10g}"


def parse_xyz(text: str) -> tuple[float, float, float]:
    parts = [p for p in str(text).replace(" ", ",").split(",") if p != ""]
    if len(parts) == 2:
        return float(parts[0]), float(parts[1]), 0.0
    if len(parts) == 3:
        return float(parts[0]), float(parts[1]), float(parts[2])
    raise CliError(f"coordinate must be x,y or x,y,z: {text!r}")


def _pt_lisp(text: str) -> str:
    x, y, z = parse_xyz(text)
    return f"(list {_num(x)} {_num(y)} {_num(z)})"


def _run(action: str, body: str, keys: list[str], timeout: float = 60.0) -> dict:
    """Wrap a lambda body that returns (list T v1 v2 ...) or (list nil 'msg')."""
    lines = [
        "(vl-load-com)",
        "(setq ccl-r (vl-catch-all-apply (function (lambda ()",
        body.rstrip(),
        "))))",
        "(if (vl-catch-all-error-p ccl-r)",
        "  (progn (write-line \"ok=0\" ccl-f) (write-line (strcat \"error=\" (vl-catch-all-error-message ccl-r)) ccl-f))",
        "  (if (null (car ccl-r))",
        "    (progn (write-line \"ok=0\" ccl-f) (write-line (strcat \"error=\" (cadr ccl-r)) ccl-f))",
        "    (progn (write-line \"ok=1\" ccl-f)",
    ]
    for i, k in enumerate(keys):
        lines.append(f'      (write-line (strcat "{k}=" (vl-prin1-to-string (nth {i + 1} ccl-r))) ccl-f)')
    lines += ["    )))"]
    src = "\n".join(lines)
    d, mn = _paren_balance(src)
    if d != 0 or mn < 0:
        raise CliError(f"internal LISP job imbalance for {action}: depth={d} min={mn}")
    res = live.run_job(action, src, timeout=timeout)
    if res.get("ok"):
        # unwrap vl-prin1 strings ("abc" -> abc) for convenience
        for k, v in list(res.items()):
            if isinstance(v, str) and len(v) >= 2 and v[0] == '"' and v[-1] == '"':
                res[k] = v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return res


# ---------------------------------------------------------------- entity authoring
_DRAW_HELP = "line|polyline|point|text|circle|arc|rect|insert"


def draw(kind: str, **kw) -> dict:
    layer = kw.get("layer") or "0"
    lname = _lstr(layer)
    pre = ""
    if kind != "insert":
        pre = f'(if (not (tblsearch "LAYER" {lname})) (command "_.-LAYER" "_N" {lname} ""))\n'
    else:
        pre = ""
    if kind == "line":
        body = pre + (
            f"(setq e (entmake (list '(0 . \"LINE\") (cons 8 {lname}) (cons 10 {_pt_lisp(kw['from'])}) "
            f"(cons 11 {_pt_lisp(kw['to'])}))))\n"
            "(if e (list T (cdr (assoc 5 (entget (entlast)))) (cdr (assoc 8 (entget (entlast))))) (list nil \"entmake LINE failed\"))"
        )
        return _run("draw", body, ["handle", "layer"])
    if kind == "rect":
        x1, y1, z1 = parse_xyz(kw["corner"])
        x2, y2, z2 = parse_xyz(kw["other"])
        pts = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
        vl = " ".join(f"(list {_num(x)} {_num(y)})" for x, y in pts)
        body = pre + (
            "(setq e (entmake (append (list '(0 . \"LWPOLYLINE\") '(100 . \"AcDbEntity\") "
            f"(cons 8 {lname}) '(100 . \"AcDbPolyline\") '(90 . 4) '(70 . 1)) "
            f"(mapcar '(lambda (p) (cons 10 p)) (list {vl})))))\n"
            "(if e (list T (cdr (assoc 5 (entget (entlast)))) (cdr (assoc 8 (entget (entlast))))) (list nil \"entmake LWPOLYLINE failed\"))"
        )
        return _run("draw", body, ["handle", "layer"])
    if kind == "point":
        body = pre + (
            f"(setq e (entmake (list '(0 . \"POINT\") (cons 8 {lname}) (cons 10 {_pt_lisp(kw['at'])}))))\n"
            "(if e (list T (cdr (assoc 5 (entget (entlast)))) (cdr (assoc 8 (entget (entlast))))) (list nil \"entmake POINT failed\"))"
        )
        return _run("draw", body, ["handle", "layer"])
    if kind == "text":
        rot = math.radians(float(kw.get("rotation") or 0.0))
        h = float(kw.get("height") or 2.5)
        style = kw.get("style")
        style_el = f"(cons 7 {_lstr(style)}) " if style else ""
        halign = int(kw.get("halign") or 0)
        ha_el = f"(cons 72 {halign}) " if halign else ""
        body = pre + (
            "(setq e (entmake (list '(0 . \"TEXT\") (cons 8 " + lname + ") (cons 10 " + _pt_lisp(kw["at"]) + ") "
            f"(cons 40 {_num(h)}) (cons 1 {_lstr(kw['text'])}) (cons 50 {rot:.10g}) {style_el}{ha_el})))\n"
            "(if e (list T (cdr (assoc 5 (entget (entlast)))) (cdr (assoc 8 (entget (entlast))))) (list nil \"entmake TEXT failed\"))"
        )
        return _run("draw", body, ["handle", "layer"])
    if kind == "circle":
        body = pre + (
            f"(setq e (entmake (list '(0 . \"CIRCLE\") (cons 8 {lname}) (cons 10 {_pt_lisp(kw['center'])}) (cons 40 {_num(kw['radius'])}))))\n"
            "(if e (list T (cdr (assoc 5 (entget (entlast)))) (cdr (assoc 8 (entget (entlast))))) (list nil \"entmake CIRCLE failed\"))"
        )
        return _run("draw", body, ["handle", "layer"])
    if kind == "arc":
        a1 = math.radians(float(kw["start"]))
        a2 = math.radians(float(kw["end"]))
        body = pre + (
            f"(setq e (entmake (list '(0 . \"ARC\") (cons 8 {lname}) (cons 10 {_pt_lisp(kw['center'])}) "
            f"(cons 40 {_num(kw['radius'])}) (cons 50 {a1:.10g}) (cons 51 {a2:.10g}))))\n"
            "(if e (list T (cdr (assoc 5 (entget (entlast)))) (cdr (assoc 8 (entget (entlast))))) (list nil \"entmake ARC failed\"))"
        )
        return _run("draw", body, ["handle", "layer"])
    if kind == "polyline":
        pts = [parse_xyz(p) for p in str(kw["points"]).replace(";", "\n").splitlines() if p.strip()]
        if len(pts) < 2:
            raise CliError("polyline needs at least two points (use ; between points)")
        closed = 1 if kw.get("closed") else 0
        width = kw.get("width")
        w_el = f"(cons 43 {_num(width)}) " if width is not None else ""
        vparts = []
        for i, (x, y, z) in enumerate(pts):
            vparts.append(f"(cons 10 (list {_num(x)} {_num(y)}))")
            if kw.get("bulge"):
                bl = [b for b in str(kw["bulge"]).split(",") if b.strip()]
                if i < len(bl):
                    vparts.append(f"(cons 42 {_num(bl[i])})")
        body = pre + (
            "(setq e (entmake (append (list '(0 . \"LWPOLYLINE\") '(100 . \"AcDbEntity\") "
            f"(cons 8 {lname}) '(100 . \"AcDbPolyline\") (cons 90 {len(pts)}) (cons 70 {closed}) {w_el}) "
            f"(list {' '.join(vparts)}))))\n"
            "(if e (list T (cdr (assoc 5 (entget (entlast)))) (cdr (assoc 8 (entget (entlast))))) (list nil \"entmake LWPOLYLINE failed\"))"
        )
        return _run("draw", body, ["handle", "layer"])
    if kind == "insert":
        blk = kw["block"]
        s = float(kw.get("scale") or 1.0)
        rot = math.radians(float(kw.get("rotation") or 0.0))
        body = (
            f"(if (not (tblsearch \"BLOCK\" {_lstr(blk)})) (list nil \"block not defined in drawing; load the CASS symbol library first\")\n"
            f"  (progn (setq e (entmake (list '(0 . \"INSERT\") (cons 8 {lname}) (cons 2 {_lstr(blk)}) "
            f"(cons 10 {_pt_lisp(kw['at'])}) (cons 41 {_num(s)}) (cons 42 {_num(s)}) (cons 43 {_num(s)}) (cons 50 {rot:.10g}))))\n"
            "    (if e (list T (cdr (assoc 5 (entget (entlast)))) (cdr (assoc 8 (entget (entlast))))) (list nil \"entmake INSERT failed\"))))"
        )
        return _run("draw", body, ["handle", "layer"])
    raise CliError(f"unknown draw kind: {kind} ({_DRAW_HELP})")


# ---------------------------------------------------------------- layers
def layer_list(timeout: float = 30.0) -> dict:
    code = r'''
(setq ccl-buf "" rec (tblnext "LAYER" T))
(while rec
  (setq ccl-buf (strcat ccl-buf
    (cdr (assoc 2 rec)) ":" (itoa (cdr (assoc 62 rec))) ":" (itoa (cdr (assoc 70 rec))) ":" (cdr (assoc 6 rec)) "|"))
  (setq rec (tblnext "LAYER")))
ccl-buf
'''
    res = live.run_lua(code, timeout=timeout)
    layers = []
    if res.get("ok"):
        s = str(res.get("result", ""))
        if s.startswith('"') and s.endswith('"'):
            s = s[1:-1]
        for part in s.split("|"):
            if not part:
                continue
            f = part.split(":")
            if len(f) >= 4:
                layers.append({"name": f[0], "color": f[1], "flags": f[2], "linetype": ":".join(f[3:])})
        res["layers"] = layers
        res["count"] = len(layers)
    return res


def layer_new(name: str, color: int = 7, linetype: str = "Continuous", timeout: float = 30.0) -> dict:
    body = (
        f'(if (tblsearch "LAYER" {_lstr(name)})\n'
        f'  (list T (cdr (assoc 2 (tblsearch "LAYER" {_lstr(name)}))) "exists")\n'
        f'  (progn (setq e (entmake (list \'(0 . "LAYER") \'(100 . "AcDbSymbolTableRecord") \'(100 . "AcDbLayerTableRecord") '
        f'(cons 2 {_lstr(name)}) \'(70 . 0) (cons 62 {int(color)}) (cons 6 {_lstr(linetype)}))))\n'
        f'    (if e (list T {_lstr(name)} "created") (list nil "entmake LAYER failed"))))'
    )
    return _run("layer", body, ["name", "status"], timeout=timeout)


def layer_set(name: str, timeout: float = 30.0) -> dict:
    body = (
        f'(if (not (tblsearch "LAYER" {_lstr(name)})) (list nil "layer not found")\n'
        f'  (progn (setvar "CLAYER" {_lstr(name)}) (list T (getvar "CLAYER"))))'
    )
    return _run("layer", body, ["layer"], timeout=timeout)


# ---------------------------------------------------------------- selection / list / erase
def _selection_lisp(selection: dict, ssvar: str = "ccl-ss") -> str:
    """Build AutoLISP lines creating a selection set in ssvar from selection dict."""
    win = selection.get("window")
    layer = selection.get("layer")
    typ = selection.get("type")
    crossing = bool(selection.get("crossing"))
    filt_parts = []
    if layer:
        filt_parts.append(f"(cons 8 {_lstr(layer)})")
    if typ:
        filt_parts.append(f"(cons 0 {_lstr(typ)})")
    filt = "(list " + " ".join(filt_parts) + ")" if filt_parts else "nil"
    lines = [f"(setq {ssvar} (ssadd))"]
    if win:
        w = live._parse_window(win)
        lines.append(f"(command \"_.ZOOM\" \"_W\" (list {_num(w[0])} {_num(w[1])}) (list {_num(w[2])} {_num(w[3])}))")
        mode = "_C" if crossing else "_W"
        lines.append(f"(setq ccl-ss0 (ssget \"{mode}\" (list {_num(w[0])} {_num(w[1])}) "
                     f"(list {_num(w[2])} {_num(w[3])}) {filt}))")
    elif layer or typ or selection.get("all"):
        lines.append(f"(setq ccl-ss0 (ssget \"_X\" {filt}))")
    else:
        lines.append("(setq ccl-ss0 nil)")
    lines.append(f"(if ccl-ss0 (setq {ssvar} ccl-ss0))")
    for h in selection.get("handles") or []:
        lines.append(f"(if (handent {_lstr(str(h).strip())}) (ssadd (handent {_lstr(str(h).strip())}) {ssvar}))")
    return "\n".join(lines)


def entities_list(selection: dict, limit: int = 200, timeout: float = 60.0) -> dict:
    if not (selection.get("window") or selection.get("layer") or selection.get("type")
            or selection.get("handles") or selection.get("all")):
        raise CliError("need a selection: --window, --layer, --type, --handle or --all")
    sel = _selection_lisp(selection)
    # Build one string per entity: handle|type|layer|geometry ; joined by \n (as literal \n)
    body = sel + "\n" + "\n".join([
        "(setq ccl-n (sslength ccl-ss) ccl-i 0 ccl-buf \"\")",
        f"(if (> ccl-n {int(limit)}) (setq ccl-n {int(limit)}))",
        "(while (< ccl-i ccl-n)",
        "  (setq ccl-e (entget (ssname ccl-ss ccl-i)) ccl-t (cdr (assoc 0 ccl-e)) ccl-g \"\")",
        "  (cond",
        "    ((= ccl-t \"LINE\") (setq ccl-g (strcat (vl-prin1-to-string (cdr (assoc 10 ccl-e))) \"->\" (vl-prin1-to-string (cdr (assoc 11 ccl-e))))))",
        "    ((= ccl-t \"TEXT\") (setq ccl-g (strcat (vl-prin1-to-string (cdr (assoc 10 ccl-e))) \" text=\" (cdr (assoc 1 ccl-e)))))",
        "    ((= ccl-t \"MTEXT\") (setq ccl-g (strcat (vl-prin1-to-string (cdr (assoc 10 ccl-e))) \" text=\" (cdr (assoc 1 ccl-e)))))",
        "    ((member ccl-t (list \"INSERT\" \"CIRCLE\" \"ARC\" \"POINT\")) (setq ccl-g (strcat \"at=\" (vl-prin1-to-string (cdr (assoc 10 ccl-e))))))",
        "    ((= ccl-t \"LWPOLYLINE\") (setq ccl-g (strcat \"pts=\" (itoa (length (vl-remove-if-not '(lambda (kv) (= (car kv) 10)) ccl-e))))))",
        "  )",
        "  (setq ccl-buf (strcat ccl-buf (cdr (assoc 5 ccl-e)) \"|\" ccl-t \"|\" (cdr (assoc 8 ccl-e)) \"|\" ccl-g (if (< (1+ ccl-i) ccl-n) \"\\n\" \"\")))",
        "  (setq ccl-i (1+ ccl-i)))",
        "(list T ccl-n ccl-buf)",
    ])
    res = _run("entities", body, ["count", "items"], timeout=timeout)
    if res.get("ok"):
        items = []
        # vl-prin1-to-string escapes newline as the two characters \n inside the
        # key=value line, so split on a literal backslash-n.
        raw_items = str(res.get("items", ""))
        for line in raw_items.split("\\n"):
            if not line.strip():
                continue
            f = line.split("|", 3)
            while len(f) < 4:
                f.append("")
            items.append({"handle": f[0], "type": f[1], "layer": f[2], "geometry": f[3]})
        res["items"] = items
        try:
            res["selected_total"] = int(res.get("count", 0))
        except ValueError:
            pass
    return res


def erase(selection: dict, timeout: float = 60.0) -> dict:
    if not (selection.get("window") or selection.get("layer") or selection.get("type")
            or selection.get("handles") or selection.get("all")):
        raise CliError("need a selection: --window, --layer, --type, --handle or --all")
    sel = _selection_lisp(selection)
    body = sel + "\n" + "\n".join([
        "(if (= (sslength ccl-ss) 0) (list nil \"selection is empty\")",
        "  (progn (setq ccl-n (sslength ccl-ss)) (command \"_.ERASE\" ccl-ss \"\") (list T ccl-n)))",
    ])
    return _run("erase", body, ["erased"], timeout=timeout)


# ---------------------------------------------------------------- CASS feature catalog (WORK.def)
def load_features() -> list[dict]:
    p = cass_home() / "system" / "WORK.def"
    if not p.is_file():
        raise CliError(f"WORK.def not found: {p}")
    out = []
    for raw in p.read_bytes().decode("gbk", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        parts = [x.strip() for x in line.split(",")]
        if len(parts) < 6:
            continue
        code, layer, idx, symbol, width = parts[0], parts[1], parts[2], parts[3], parts[4]
        name = ",".join(parts[5:]).strip()
        out.append({"code": code, "layer": layer, "index": idx, "symbol": symbol,
                    "width": width, "name": name})
    return out


def feature_search(q: str, limit: int = 50) -> dict:
    items = load_features()
    ql = (q or "").lower()
    hits = [it for it in items if (not ql) or ql in it["name"].lower()
            or ql in it["code"].lower() or ql in it["layer"].lower() or ql in it["symbol"].lower()]
    return {"ok": True, "total": len(items), "count": len(hits), "items": hits[:limit]}


def feature_show(code: str) -> dict:
    items = load_features()
    exact = [it for it in items if it["code"] == code]
    if not exact:
        exact = [it for it in items if it["code"].lower() == code.lower()]
    if not exact:
        return fail(f"feature code not found: {code}")
    return {"ok": True, "count": len(exact), "items": exact}


def _symbol_file(symbol: str):
    """Find <symbol>.dwg in CASS BLOCKS (case-insensitive)."""
    blocks = cass_home() / "BLOCKS"
    if not blocks.is_dir():
        return None
    want = (symbol or "").strip().lower() + ".dwg"
    for f in blocks.iterdir():
        if f.is_file() and f.name.lower() == want:
            return f
    return None


def feature_draw(code: str, at: str, scale: float = 1.0, rotation: float = 0.0,
                  timeout: float = 60.0) -> dict:
    """Insert a CASS point-symbol block (BLOCKS/<symbol>.dwg) on the WORK.def layer
    and attach SOUTH XData = (1000 . code), matching CASS's native point feature."""
    items = load_features()
    exact = [it for it in items if it["code"] == code] or \
            [it for it in items if it["code"].lower() == code.lower()]
    if not exact:
        return fail(f"feature code not found: {code}")
    entry = exact[0]
    sym_file = _symbol_file(entry["symbol"])
    if sym_file is None:
        return fail(f"no point-symbol block for code {code} (symbol='{entry['symbol']}', "
                    f"name='{entry['name']}'); this is likely a line/area feature - "
                    f"use 'feature draw-line --code {code} --points ...' or a CASS menu command",
                    code=code, layer=entry["layer"], symbol=entry["symbol"], name=entry["name"])
    x, y, z = parse_xyz(at)
    layer = entry["layer"]
    rot = math.radians(float(rotation))
    path = sym_file.as_posix()
    pre = f'(if (not (tblsearch "LAYER" {_lstr(layer)})) (command "_.-LAYER" "_N" {_lstr(layer)} ""))\n'
    # If the block is already defined, entmake an INSERT directly (no command
    # prompts, no -INSERT redefinition question). First use loads the DWG file
    # from the CASS BLOCKS folder through -INSERT (AutoCAD defines the block).
    pt = f"(list {_num(x)} {_num(y)} {_num(z)})"
    body = pre + (
        f"(if (not (tblsearch \"BLOCK\" {_lstr(entry['symbol'])}))\n"
        f"  (progn (command \"_.-INSERT\" {_lstr(path)} {pt} {_num(scale)} {_num(scale)} {rot:.10g}) "
        "(setq ent (entlast)))\n"
        "  (progn (setq doc (vla-get-ActiveDocument (vlax-get-acad-object)))\n"
        f"    (setq obj (vla-InsertBlock (vla-get-ModelSpace doc) (vlax-3d-point {pt}) {_lstr(entry['symbol'])} "
        f"{_num(scale)} {_num(scale)} {_num(scale)} {rot:.10g}))\n"
        "    (setq ent (entlast))))\n"
        "(if (not (tblsearch \"APPID\" \"SOUTH\")) (regapp \"SOUTH\"))\n"
        "(setq ed (entget ent))\n"
        f"(setq ed (subst (cons 8 {_lstr(layer)}) (assoc 8 ed) ed))\n"
        f"(setq ed (append ed (list (list -3 (list \"SOUTH\" (cons 1000 {_lstr(code)}))))))\n"
        "(entmod ed)\n"
        "(setq ed2 (entget ent '(\"SOUTH\")))\n"
        "(setq xd (cdr (assoc -3 ed2)))\n"
        "(list T (cdr (assoc 5 ed2)) (cdr (assoc 2 ed2)) (cdr (assoc 8 ed2)) "
        "(if xd (cdr (assoc 1000 (cdr (car xd)))) nil))"
    )
    res = _run("feature-draw", body, ["handle", "block", "layer", "xdata"], timeout=timeout)
    if res.get("ok"):
        res.update({"code": code, "name": entry["name"], "symbol": entry["symbol"],
                    "symbol_file": str(sym_file), "at": [x, y, z], "scale": scale, "rotation": rotation})
    return res


def _symbol_is_block(symbol: str) -> bool:
    return _symbol_file(symbol) is not None


def feature_draw_line(code: str, points: str, closed: bool = False, width: float | None = None,
                      linetype: str | None = None, timeout: float = 60.0) -> dict:
    """Create a CASS line/area feature as LWPOLYLINE on the WORK.def layer with
    the feature linetype and SOUTH XData (1000 . code) + (1040 . width)."""
    items = load_features()
    exact = [it for it in items if it["code"] == code] or \
            [it for it in items if it["code"].lower() == code.lower()]
    if not exact:
        return fail(f"feature code not found: {code}")
    entry = exact[0]
    if _symbol_is_block(entry["symbol"]):
        return fail(f"code {code} is a point-symbol feature (symbol={entry['symbol']}); "
                    f"use 'feature draw' instead", code=code, name=entry["name"])
    pts = [parse_xyz(p) for p in str(points).replace(";", "\n").splitlines() if p.strip()]
    if len(pts) < 2:
        return fail("points needs at least two vertices: 'x,y;x,y;...'")
    try:
        w_def = float(entry["width"])
    except (TypeError, ValueError):
        w_def = 0.0
    w_x = w_def if width is None else float(width)
    w_geom = 0.0 if width is None else float(width)
    lt = linetype or entry["symbol"] or "Continuous"
    layer = entry["layer"]
    coords = " ".join(f"(list {_num(px)} {_num(py)})" for px, py, _ in pts)
    pre = f'(if (not (tblsearch "LAYER" {_lstr(layer)})) (command "_.-LAYER" "_N" {_lstr(layer)} ""))\n'
    body = pre + (
        f"(setq ccl-lt {_lstr(lt)})\n"
        f"(if (not (tblsearch \"LTYPE\" ccl-lt)) (setq ccl-lt \"Continuous\"))\n"
        "(setq e (entmake (append (list '(0 . \"LWPOLYLINE\") '(100 . \"AcDbEntity\") "
        f"(cons 8 {_lstr(layer)}) (cons 6 ccl-lt) '(100 . \"AcDbPolyline\") '(90 . {len(pts)}) (cons 70 {1 if closed else 0}) "
        f"(cons 43 {_num(w_geom)})) (mapcar '(lambda (p) (cons 10 p)) (list {coords})))))\n"
        "(setq ent (if e (entlast) nil))\n"
        "(if (not (tblsearch \"APPID\" \"SOUTH\")) (regapp \"SOUTH\"))\n"
        "(setq ed (entget ent))\n"
        f"(setq ed (append ed (list (list -3 (list \"SOUTH\" (cons 1000 {_lstr(code)}) (cons 1040 {_num(w_x)}))))))\n"
        "(entmod ed)\n"
        "(setq ed2 (entget ent '(\"SOUTH\")))\n"
        "(setq xd (cdr (assoc -3 ed2)))\n"
        "(setq xdcode (if xd (cdr (assoc 1000 (cdr (car xd)))) nil))\n"
        "(setq xdwidth (if xd (cdr (assoc 1040 (cdr (car xd)))) nil))\n"
        "(list T (cdr (assoc 5 ed2)) (cdr (assoc 8 ed2)) (cdr (assoc 6 ed2)) "
        "(itoa (logand 1 (cdr (assoc 70 ed2)))) xdcode xdwidth)"
    )
    res = _run("feature-draw-line", body,
               ["handle", "layer", "linetype", "closed", "xdata_code", "xdata_width"], timeout=timeout)
    if res.get("ok"):
        res.update({"code": code, "name": entry["name"], "symbol": entry["symbol"],
                    "vertices": len(pts), "width_geom": w_geom, "xdata_width_expected": w_x})
    return res
