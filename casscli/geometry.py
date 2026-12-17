# -*- coding: utf-8 -*-
"""Coordinate-level geometry operations on the live CASS drawing.

* snap : find the nearest geometric snap point (end/mid/ins/cen/vert/quad/nea)
         to a given coordinate, in drawing units (deterministic tolerance, no
         screen aperture, no dependence on the current view).
* copy : run AutoCAD's COPY command with a selection set and a base point ->
         destination point.  Both points may be snapped to existing geometry
         (e.g. snap base to an endpoint, destination to another insertion point).
* move : same selection/base/destination mechanics using the MOVE command.

The snap candidate generator is plain AutoLISP scanning entities of the current
drawing (ssget "_X"); it does not rely on OSNAP aperture or viewport visibility.
"""
from __future__ import annotations

import time

from . import live
from .util import CliError, fail, ok, runtime_lock

# ---------------------------------------------------------------- AutoLISP geometry
LISP_GEOM = r'''
(defun cg:d2 (a b)
  (+ (expt (- (car a) (car b)) 2.0) (expt (- (cadr a) (cadr b)) 2.0)))

(defun cg:mid (a b)
  (list (/ (+ (car a) (car b)) 2.0) (/ (+ (cadr a) (cadr b)) 2.0) 0.0))

(defun cg:seg-near (p a b / dx dy l2 tt)
  (setq dx (- (car b) (car a)) dy (- (cadr b) (cadr a))
        l2 (+ (* dx dx) (* dy dy)))
  (if (= l2 0.0) a
    (progn
      (setq tt (/ (+ (* (- (car p) (car a)) dx)
                     (* (- (cadr p) (cadr a)) dy)) l2))
      (if (< tt 0.0) (setq tt 0.0))
      (if (> tt 1.0) (setq tt 1.0))
      (list (+ (car a) (* tt dx)) (+ (cadr a) (* tt dy)) 0.0))))

(defun cg:add (p m)
  (if (and p (member m cg:modes))
    (progn
      (setq d (cg:d2 p cg:q))
      (if (<= d cg:bestd)
        (setq cg:bestd d cg:best p cg:bestm m))))
  (princ))

(defun cg:snap-near (q modes tol ss / i e typ p1 p2 p c r a1 a2 ang pts n j a b closed)
  (setq cg:q q cg:modes modes cg:best nil cg:bestm nil cg:bestd (* (float tol) (float tol)))
  (setq ss (if ss ss (ssget "_X")))
  (if ss
    (progn
      (setq i 0)
      (repeat (sslength ss)
        (setq e (entget (ssname ss i)) typ (cdr (assoc 0 e)))
        (cond
          ((= typ "LINE")
           (setq p1 (cdr (assoc 10 e)) p2 (cdr (assoc 11 e)))
           (cg:add p1 "end") (cg:add p2 "end")
           (cg:add (cg:mid p1 p2) "mid")
           (cg:add (cg:seg-near cg:q p1 p2) "nea"))
          ((= typ "LWPOLYLINE")
           (setq pts (mapcar '(lambda (p) (list (car p) (cadr p) 0.0))
                             (mapcar 'cdr (vl-remove-if-not '(lambda (kv) (= (car kv) 10)) e)))
                 closed (= 1 (logand 1 (cdr (assoc 70 e))))
                 n (length pts) j 0)
           (foreach p pts (cg:add p "end") (cg:add p "vert"))
           (if (> n 1)
             (while (< j (if closed n (1- n)))
               (setq a (nth j pts) b (nth (rem (1+ j) n) pts))
               (cg:add (cg:mid a b) "mid")
               (cg:add (cg:seg-near cg:q a b) "nea")
               (setq j (1+ j)))))
          ((= typ "CIRCLE")
           (setq c (cdr (assoc 10 e)) r (cdr (assoc 40 e)))
           (cg:add c "cen")
           (foreach ang (list 0.0 (/ pi 2.0) pi (* 1.5 pi)) (cg:add (polar c ang r) "quad"))
           (cg:add (polar c (angle c cg:q) r) "nea"))
          ((= typ "ARC")
           (setq c (cdr (assoc 10 e)) r (cdr (assoc 40 e))
                 a1 (cdr (assoc 50 e)) a2 (cdr (assoc 51 e)))
           (if (< a2 a1) (setq a2 (+ a2 (* 2.0 pi))))
           (cg:add (polar c a1 r) "end")
           (cg:add (polar c a2 r) "end")
           (cg:add (polar c (+ a1 (/ (- a2 a1) 2.0)) r) "mid")
           (cg:add c "cen")
           (foreach ang (list 0.0 (/ pi 2.0) pi (* 1.5 pi))
             (if (and (>= ang a1) (<= ang a2)) (cg:add (polar c ang r) "quad")))
           (if (and (>= (angle c cg:q) a1) (<= (angle c cg:q) a2))
             (cg:add (polar c (angle c cg:q) r) "nea")))
          ((member typ (list "INSERT" "TEXT" "MTEXT"))
           (cg:add (cdr (assoc 10 e)) "ins"))
          ((= typ "POINT")
           (cg:add (cdr (assoc 10 e)) "ins"))
        )
        (setq i (1+ i)))))
  (if cg:best (list cg:best cg:bestm)))

(defun cg:snap-str (modes)
  (if (listp modes) modes (list modes)))
'''


def _pt_lisp(pt) -> str:
    x, y = float(pt[0]), float(pt[1])
    z = float(pt[2]) if len(pt) > 2 else 0.0
    return f"(list {x:.10g} {y:.10g} {z:.10g})"


def _lisp_str(s: str) -> str:
    return '"' + str(s).replace("\\", "/").replace('"', '\\"') + '"'


def _modes_lisp(modes) -> str:
    if isinstance(modes, str):
        items = [m.strip() for m in modes.replace(";", ",").split(",") if m.strip()]
    else:
        items = [str(m).strip() for m in (modes or []) if str(m).strip()]
    # quoted list: ("end" "mid") alone would be evaluated as a function call
    return "'(" + " ".join(_lisp_str(m) for m in items) + ")"


def _parse_pt_text(text: str):
    import re

    nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", str(text))]
    return nums[:3] if len(nums) >= 2 else None


# ---------------------------------------------------------------- snap
def snap_job_body(x: float, y: float, modes: str, tol: float, layer: str | None = None) -> str:
    layer_f = f'(ssget "_X" (list (cons 8 {_lisp_str(layer)})))' if layer else "nil"
    pt = f"(list {x:.10g} {y:.10g} 0.0)"
    lines = [
        "(vl-load-com)",
        LISP_GEOM,
        "(setq ccl-r (vl-catch-all-apply (function (lambda () (cg:snap-near "
        + pt + " " + _modes_lisp(modes) + f" {float(tol):.10g} " + layer_f + ")))))",
        "(if (vl-catch-all-error-p ccl-r)",
        "  (progn",
        '    (write-line "ok=0" ccl-f)',
        '    (write-line (strcat "error=" (vl-catch-all-error-message ccl-r)) ccl-f))',
        "  (progn",
        '    (write-line "ok=1" ccl-f)',
        '    (write-line (strcat "found=" (if ccl-r "1" "0")) ccl-f)',
        "    (if ccl-r",
        "      (progn",
        '        (write-line (strcat "point=" (vl-prin1-to-string (car ccl-r))) ccl-f)',
        '        (write-line (strcat "mode=" (cadr ccl-r)) ccl-f)',
        f'        (write-line (strcat "distance=" (vl-prin1-to-string (distance {pt} (car ccl-r)))) ccl-f))))',
        "  )",
    ]
    return "\n".join(lines)


def snap(point: str, modes: str = "end,mid,ins,cen,vert,quad,nea", tol: float = 1.0,
         layer: str | None = None, timeout: float = 60.0) -> dict:
    """Nearest snap point to `point` of the chosen modes within `tol` drawing units."""
    from .live import _parse_point

    x, y = _parse_point(point, "point")
    job = snap_job_body(x, y, modes, tol, layer)
    res = live.run_job("snap", job, timeout=timeout)
    if res.get("ok"):
        found = res.get("found") == "1"
        nums = _parse_pt_text(res.get("point", "")) if found else None
        res["found"] = found
        res["point_arg"] = [x, y, 0.0]
        if nums:
            res["snapped"] = nums
            res["snap_point"] = {"x": nums[0], "y": nums[1], "z": nums[2] if len(nums) > 2 else 0.0}
            res["snap_mode"] = res.get("mode")
            try:
                res["distance"] = float(res.get("distance", "0"))
            except ValueError:
                pass
        else:
            res["snapped"] = None
        res["requested_modes"] = modes
        res["tol"] = float(tol)
    return res


# ---------------------------------------------------------------- copy / move
def _has_base(selection: dict) -> bool:
    return bool(selection.get("window") or selection.get("layer") or selection.get("type")
                or selection.get("all"))


def copy_move(op: str, selection: dict, base: str | None = None, target: str | None = None,
              delta: str | None = None, snap_from: str | None = None, snap_to: str | None = None,
              tol_from: float = 1.0, tol_to: float = 1.0,
              timeout: float = 120.0) -> dict:
    """op is 'copy' or 'move'.  Selection: window(x1,y1,x2,y2[,crossing]), layer, type, handles, all.

    Snapping is resolved first through the snap job (clear errors); the final
    COPY/MOVE job then receives explicit base/target coordinates.
    """
    if op not in ("copy", "move"):
        raise CliError("op must be copy or move")
    if delta and target:
        raise CliError("give either --delta or --to, not both")
    if not delta and not target:
        raise CliError("give --to x,y or --delta dx,dy")
    if not _has_base(selection) and not selection.get("handles"):
        raise CliError("need a selection: --window, --layer, --type, --handle or --all")

    from .live import _parse_point

    snapf_mode, snapt_mode = "none", "none"
    if delta:
        dx, dy = _parse_point(delta, "delta")
        bx, by = _parse_point(base, "from") if base is not None else (0.0, 0.0)
        tx, ty = bx + dx, by + dy
    else:
        if not base:
            raise CliError("--from x,y is required with --to")
        bx, by = _parse_point(base, "from")
        if snap_from:
            r = snap(f"{bx},{by}", modes=snap_from, tol=tol_from, timeout=min(timeout, 60))
            if not (r.get("ok") and r.get("found")):
                return fail(f"snap-from failed near ({bx},{by}) modes={snap_from} tol={tol_from}: "
                            f"{r.get('error', 'no candidate')}", stage="snap-from", selected=selection)
            sp = r["snapped"]
            bx, by = sp[0], sp[1]
            snapf_mode = r.get("mode", "snap")
        tx, ty = _parse_point(target, "to")
        if snap_to:
            r = snap(f"{tx},{ty}", modes=snap_to, tol=tol_to, timeout=min(timeout, 60))
            if not (r.get("ok") and r.get("found")):
                return fail(f"snap-to failed near ({tx},{ty}) modes={snap_to} tol={tol_to}: "
                            f"{r.get('error', 'no candidate')}", stage="snap-to", selected=selection)
            sp = r["snapped"]
            tx, ty = sp[0], sp[1]
            snapt_mode = r.get("mode", "snap")

    # selection ssget expression
    win = selection.get("window")
    layer = selection.get("layer")
    typ = selection.get("type")
    crossing = bool(selection.get("crossing"))
    filt_parts = []
    if layer:
        filt_parts.append(f"(cons 8 {_lisp_str(layer)})")
    if typ:
        filt_parts.append(f"(cons 0 {_lisp_str(typ)})")
    filt = "(list " + " ".join(filt_parts) + ")" if filt_parts else "nil"

    lisp = ["(vl-load-com)", LISP_GEOM,
            "(setq ccl-ss (ssadd))",
            "(setq ccl-win nil)"]
    if win:
        w = live._parse_window(win)
        lisp.append(f"(setq ccl-win (list {w[0]:.10g} {w[1]:.10g} {w[2]:.10g} {w[3]:.10g}))")
        lisp.append(f"(command \"_.ZOOM\" \"_W\" (list {w[0]:.10g} {w[1]:.10g}) (list {w[2]:.10g} {w[3]:.10g}))")
        mode = "_C" if crossing else "_W"
        lisp.append(f"(setq ccl-ss0 (ssget \"{mode}\" (list {w[0]:.10g} {w[1]:.10g}) "
                    f"(list {w[2]:.10g} {w[3]:.10g}) {filt}))")
    elif layer or typ or selection.get("all"):
        mode = "_X"
        lisp.append(f"(setq ccl-ss0 (ssget \"{mode}\" {filt}))")
    else:
        lisp.append("(setq ccl-ss0 nil)")
    lisp.append("(if ccl-ss0 (setq ccl-ss ccl-ss0))")
    for h in selection.get("handles") or []:
        lisp.append(f"(if (handent {_lisp_str(str(h).strip())}) "
                    f"(ssadd (handent {_lisp_str(str(h).strip())}) ccl-ss))")

    lisp += [
        f"(setq ccl-base {_pt_lisp((bx, by, 0.0))} ccl-target {_pt_lisp((tx, ty, 0.0))})",
        f"(setq ccl-snapf {_lisp_str(snapf_mode)} ccl-snapt {_lisp_str(snapt_mode)})",
        "(setq ccl-r (vl-catch-all-apply (function (lambda ()",
        "  (setq ccl-nsel (sslength ccl-ss))",
        "  (if (= ccl-nsel 0)",
        "    (list nil \"selection is empty\")",
        "    (progn",
        "      (setq ccl-all (ssget \"_X\") ccl-before (if ccl-all (sslength ccl-all) 0))",
        f"      (command \"_.{op.upper()}\" ccl-ss \"\" ccl-base ccl-target" + (" \"\"" if op == "copy" else "") + ")",
        "      (setq ccl-all2 (ssget \"_X\") ccl-after (if ccl-all2 (sslength ccl-all2) 0))",
        "      (list T ccl-base ccl-target ccl-nsel ccl-before ccl-after ccl-snapf ccl-snapt)))))))",
        "(if (vl-catch-all-error-p ccl-r)",
        "  (progn (write-line \"ok=0\" ccl-f)",
        "         (write-line (strcat \"error=\" (vl-catch-all-error-message ccl-r)) ccl-f))",
        "  (if (null (car ccl-r))",
        "    (progn (write-line \"ok=0\" ccl-f) (write-line (strcat \"error=\" (cadr ccl-r)) ccl-f))",
        "    (progn (write-line \"ok=1\" ccl-f)",
        "      (write-line (strcat \"base=\" (vl-prin1-to-string (cadr ccl-r))) ccl-f)",
        "      (write-line (strcat \"target=\" (vl-prin1-to-string (caddr ccl-r))) ccl-f)",
        "      (write-line (strcat \"selected=\" (itoa (cadddr ccl-r))) ccl-f)",
        "      (write-line (strcat \"entities_before=\" (itoa (nth 4 ccl-r))) ccl-f)",
        "      (write-line (strcat \"entities_after=\" (itoa (nth 5 ccl-r))) ccl-f)",
        "      (write-line (strcat \"snap_from=\" (nth 6 ccl-r)) ccl-f)",
        "      (write-line (strcat \"snap_to=\" (nth 7 ccl-r)) ccl-f))))",
    ]
    body = "\n".join(lisp)
    res = live.run_job(op, body, timeout=timeout)
    if res.get("ok"):
        b = _parse_pt_text(res.get("base", ""))
        t = _parse_pt_text(res.get("target", ""))
        res["base_point"] = b
        res["target_point"] = t
        if b and t:
            res["delta"] = [round(t[i] - b[i], 6) for i in range(min(len(b), len(t)))]
        for k in ("selected", "entities_before", "entities_after"):
            try:
                res[k] = int(res.get(k, "0"))
            except ValueError:
                pass
    return res
