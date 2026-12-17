# -*- coding: utf-8 -*-
"""Drawing-state snapshot and declarative expectation checks.

Used by the transactional task runner (`casscli task run`) and exposed directly
as `casscli snapshot`.  The snapshot is intentionally cheap: one AutoLISP job
that walks `ssget "_X"` plus the layer table and reports counts by entity type
and layer, XData counts, current layer/layout and database extents.  It is a
state fingerprint for read-back assertions, not a full DWG serializer.
"""
from __future__ import annotations

import re

from . import live
from .util import CliError, ok

EXPECT_OPS = {
    "eq", "ne", "exists", "truthy", "falsy", "gt", "gte", "lt", "lte",
    "contains", "not_contains", "startswith", "endswith", "regex", "in",
    "len_eq", "len_gte", "len_lte",
}
VALUE_OPS = EXPECT_OPS - {"exists", "truthy", "falsy"}

# Keys that must survive SaveAs + reopen unchanged.  drawing/prefix/dbmod are
# intentionally excluded: they describe the staged path and dirty flags, not
# drawing content.
CORE_SNAPSHOT_KEYS = (
    "entity_count", "type_counts", "layer_names", "layer_entity_counts",
    "xdata_entities", "south_xdata", "extmin", "extmax", "clayer", "ctab",
)


def _pairs_to_int_map(raw: str) -> dict:
    out = {}
    for part in str(raw or "").split(";"):
        part = part.strip()
        if not part or ":" not in part:
            continue
        key, val = part.rsplit(":", 1)
        try:
            out[key] = int(val)
        except ValueError:
            out[key] = val
    return {k: out[k] for k in sorted(out)}


def _comma_list(raw: str) -> list[str]:
    return sorted({x.strip() for x in str(raw or "").split(",") if x.strip()})


def snapshot(timeout: float = 60.0) -> dict:
    """Return a lightweight, structured snapshot of the active drawing."""
    # All AutoLISP expressions are ASCII.  The body writes key=value lines via
    # live.run_job's prepared result file handle `ccl-f`.
    setup = "\n".join([
        "(setq ccl-ss (ssget \"_X\") ccl-n (if ccl-ss (sslength ccl-ss) 0) ccl-i 0 "
        "ccl-types nil ccl-layers nil ccl-xd 0 ccl-south 0)",
        "(while (< ccl-i ccl-n)",
        "  (setq ccl-e (entget (ssname ccl-ss ccl-i)))",
        "  (if ccl-e",
        "    (progn",
        "      (setq ccl-t (cdr (assoc 0 ccl-e)))",
        "      (if (null ccl-t) (setq ccl-t \"\"))",
        "      (setq ccl-l (cdr (assoc 8 ccl-e)))",
        "      (if (null ccl-l) (setq ccl-l \"\"))",
        "      (if (assoc ccl-t ccl-types)",
        "        (setq ccl-types (subst (cons ccl-t (1+ (cdr (assoc ccl-t ccl-types)))) "
        "(assoc ccl-t ccl-types) ccl-types))",
        "        (setq ccl-types (cons (cons ccl-t 1) ccl-types)))",
        "      (if (assoc ccl-l ccl-layers)",
        "        (setq ccl-layers (subst (cons ccl-l (1+ (cdr (assoc ccl-l ccl-layers)))) "
        "(assoc ccl-l ccl-layers) ccl-layers))",
        "        (setq ccl-layers (cons (cons ccl-l 1) ccl-layers)))",
        "      (if (assoc -3 ccl-e)",
        "        (progn",
        "          (setq ccl-xd (1+ ccl-xd))",
        "          (if (or (assoc \"SOUTH\" (cdr (assoc -3 ccl-e))) "
        "(assoc \"south\" (cdr (assoc -3 ccl-e))))",
        "            (setq ccl-south (1+ ccl-south)))))))",
        "  (setq ccl-i (1+ ccl-i)))",
        "(setq ccl-ts \"\" ccl-ls \"\")",
        "(foreach ccl-kv ccl-types",
        "  (setq ccl-ts (strcat ccl-ts (car ccl-kv) \":\" (itoa (cdr ccl-kv)) \";\")))",
        "(foreach ccl-kv ccl-layers",
        "  (setq ccl-ls (strcat ccl-ls (car ccl-kv) \":\" (itoa (cdr ccl-kv)) \";\")))",
        "(setq ccl-ln \"\" ccl-tl (tblnext \"LAYER\" T))",
        "(while ccl-tl",
        "  (setq ccl-ln (strcat ccl-ln (cdr (assoc 2 ccl-tl)) \",\"))",
        "  (setq ccl-tl (tblnext \"LAYER\")))",
    ])
    lines = [
        setup,
        "(write-line \"ok=1\" ccl-f)",
        "(write-line (strcat \"drawing=\" (getvar \"DWGNAME\")) ccl-f)",
        "(write-line (strcat \"prefix=\" (getvar \"DWGPREFIX\")) ccl-f)",
        "(write-line (strcat \"clayer=\" (getvar \"CLAYER\")) ccl-f)",
        "(write-line (strcat \"ctab=\" (getvar \"CTAB\")) ccl-f)",
        "(write-line (strcat \"dbmod=\" (itoa (getvar \"DBMOD\"))) ccl-f)",
        "(write-line (strcat \"entity_count=\" (itoa ccl-n)) ccl-f)",
        "(write-line (strcat \"type_counts=\" ccl-ts) ccl-f)",
        "(write-line (strcat \"layer_entity_counts=\" ccl-ls) ccl-f)",
        "(write-line (strcat \"layer_names=\" ccl-ln) ccl-f)",
        "(write-line (strcat \"xdata_entities=\" (itoa ccl-xd)) ccl-f)",
        "(write-line (strcat \"south_xdata=\" (itoa ccl-south)) ccl-f)",
        "(write-line (strcat \"extmin=\" (vl-prin1-to-string (getvar \"EXTMIN\"))) ccl-f)",
        "(write-line (strcat \"extmax=\" (vl-prin1-to-string (getvar \"EXTMAX\"))) ccl-f)",
    ]
    res = live.run_job("snapshot", "\n".join(lines), timeout=timeout)
    if not res.get("ok"):
        return res
    for key in ("dbmod", "entity_count", "xdata_entities", "south_xdata"):
        try:
            res[key] = int(res.get(key, "0"))
        except (TypeError, ValueError):
            pass
    res["type_counts"] = _pairs_to_int_map(res.get("type_counts", ""))
    res["layer_entity_counts"] = _pairs_to_int_map(res.get("layer_entity_counts", ""))
    res["layer_names"] = _comma_list(res.get("layer_names", ""))
    res["drawing_name"] = res.get("drawing")
    if res.get("prefix"):
        res["drawing"] = res.get("prefix", "") + res.get("drawing", "")
    return res


# ------------------------------------------------------------------ expectations
def normalize_expectations(expect) -> list[dict]:
    if expect is None:
        return []
    if isinstance(expect, dict):
        items = [expect]
    elif isinstance(expect, (list, tuple)):
        items = list(expect)
    else:
        raise CliError("expect must be a JSON object or array of objects")
    out = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise CliError(f"expect[{i}] is not an object")
        path = item.get("path")
        if not isinstance(path, str) or not path.strip():
            raise CliError(f"expect[{i}].path must be a non-empty string")
        op = item.get("op", "eq")
        if op not in EXPECT_OPS:
            raise CliError(f"expect[{i}].op={op!r} is not supported")
        if op in VALUE_OPS and "value" not in item:
            raise CliError(f"expect[{i}] with op={op!r} needs a 'value' field")
        out.append({"path": path.strip(), "op": op, "value": item.get("value")})
    return out


def _lookup(obj, path: str):
    cur = obj
    for token in path.split("."):
        if isinstance(cur, dict):
            if token not in cur:
                return False, None
            cur = cur[token]
        elif isinstance(cur, (list, tuple)):
            try:
                idx = int(token)
            except ValueError:
                return False, None
            if idx < -len(cur) or idx >= len(cur):
                return False, None
            cur = cur[idx]
        else:
            return False, None
    return True, cur


def _num(value):
    if isinstance(value, bool):
        raise ValueError("bool is not a numeric value")
    return float(value)


def _eq(a, b) -> bool:
    if a == b:
        return True
    try:
        return _num(a) == _num(b)
    except (TypeError, ValueError):
        return False


def _compare(actual, op: str, expected) -> bool:
    if op == "exists":
        return actual[0]
    if op == "truthy":
        return bool(actual[1]) if actual[0] else False
    if op == "falsy":
        return (not bool(actual[1])) if actual[0] else True
    if not actual[0]:
        return False
    got = actual[1]
    try:
        if op == "eq":
            return _eq(got, expected)
        if op == "ne":
            return not _eq(got, expected)
        if op in {"gt", "gte", "lt", "lte"}:
            g, e = _num(got), _num(expected)
            return {"gt": g > e, "gte": g >= e, "lt": g < e, "lte": g <= e}[op]
        if op == "contains":
            if isinstance(got, dict):
                return expected in got
            if isinstance(got, (list, tuple, set)):
                return expected in got
            return str(expected) in str(got)
        if op == "not_contains":
            if isinstance(got, dict):
                return expected not in got
            if isinstance(got, (list, tuple, set)):
                return expected not in got
            return str(expected) not in str(got)
        if op == "startswith":
            return str(got).startswith(str(expected))
        if op == "endswith":
            return str(got).endswith(str(expected))
        if op == "regex":
            return re.search(str(expected), str(got)) is not None
        if op == "in":
            if isinstance(expected, (list, tuple, set, dict)):
                return got in expected
            return str(got) in str(expected)
        if op in {"len_eq", "len_gte", "len_lte"}:
            n = len(got)
            e = int(expected)
            return {"len_eq": n == e, "len_gte": n >= e, "len_lte": n <= e}[op]
    except (TypeError, ValueError):
        return False
    return False


def check_expectations(obj: dict, expect) -> list[dict]:
    """Return a list of failure records (empty list means all passed)."""
    failures = []
    for item in normalize_expectations(expect):
        found, actual = _lookup(obj, item["path"])
        matched = _compare((found, actual), item["op"], item.get("value"))
        if not matched:
            got = actual if found else "<missing>"
            failures.append({
                "path": item["path"],
                "op": item["op"],
                "expected": item.get("value"),
                "actual": got,
            })
    return failures


def compare_snapshots(before: dict, after: dict, keys=CORE_SNAPSHOT_KEYS) -> list[dict]:
    diffs = []
    for key in keys:
        b, a = before.get(key), after.get(key)
        if b != a:
            diffs.append({"key": key, "before": b, "after": a})
    return diffs


def snapshot_summary(snap: dict) -> dict:
    """Small summary suitable for compact logs/evidence."""
    return {
        "entity_count": snap.get("entity_count"),
        "type_counts": snap.get("type_counts"),
        "layer_entity_counts": snap.get("layer_entity_counts"),
        "layer_names": snap.get("layer_names"),
        "xdata_entities": snap.get("xdata_entities"),
        "south_xdata": snap.get("south_xdata"),
        "extmin": snap.get("extmin"),
        "extmax": snap.get("extmax"),
        "clayer": snap.get("clayer"),
        "ctab": snap.get("ctab"),
    }
