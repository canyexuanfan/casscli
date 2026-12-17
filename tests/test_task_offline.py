# -*- coding: utf-8 -*-
"""Offline regression tests for snapshot expectations and task-plan validation.

Run with the project python:
    python tests/test_task_offline.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from casscli import task, verify  # noqa: E402


def main():
    # --- expectation checks -------------------------------------------------
    result = {
        "ok": True,
        "handle": "A1",
        "layer": "TASK_VERIFY",
        "selected_total": 2,
        "items": [{"type": "LINE", "layer": "TASK_VERIFY"},
                  {"type": "TEXT", "layer": "TASK_VERIFY"}],
        "entity_count": 10,
        "layer_names": ["0", "TASK_VERIFY"],
        "layer_entity_counts": {"TASK_VERIFY": 2},
    }
    expect = [
        {"path": "handle", "op": "exists"},
        {"path": "layer", "op": "eq", "value": "TASK_VERIFY"},
        {"path": "selected_total", "op": "gte", "value": 2},
        {"path": "items.0.type", "op": "eq", "value": "LINE"},
        {"path": "entity_count", "op": "eq", "value": "10"},
        {"path": "layer_names", "op": "contains", "value": "TASK_VERIFY"},
        {"path": "layer_names", "op": "len_eq", "value": 2},
    ]
    assert verify.check_expectations(result, expect) == []

    failures = verify.check_expectations(result, [
        {"path": "missing", "op": "exists"},
        {"path": "selected_total", "op": "lt", "value": 1},
        {"path": "layer", "op": "startswith", "value": "OTHER_"},
    ])
    assert len(failures) == 3, failures

    # --- snapshot comparison ------------------------------------------------
    before = {"entity_count": 1, "type_counts": {"LINE": 1}, "layer_names": ["0"]}
    after = {"entity_count": 2, "type_counts": {"LINE": 2}, "layer_names": ["0"]}
    diffs = verify.compare_snapshots(before, after, keys=("entity_count", "type_counts"))
    assert len(diffs) == 2, diffs

    # --- plan validation ----------------------------------------------------
    plan = {
        "name": "offline-plan",
        "steps": [
            {"name": "line", "args": ["draw", "line", "--from", "0,0", "--to", "1,0"],
             "expect": [{"path": "handle", "op": "exists"}],
             "state_expect": [{"path": "layer_entity_counts.T", "op": "eq", "value": 1}]},
            {"args": ["entities", "--layer", "T", "--limit", "10"],
             "expect": [{"path": "items.0.type", "op": "eq", "value": "LINE"}]},
        ],
        "pre_expect": [{"path": "entity_count", "op": "gte", "value": 0}],
        "final_expect": [{"path": "ok", "op": "eq", "value": True}],
    }
    norm = task.validate_plan(plan)
    assert norm["name"] == "offline-plan"
    assert len(norm["steps"]) == 2
    assert norm["steps"][1]["name"] == "step-2: entities"
    assert len(norm["steps"][0]["state_expect"]) == 1
    assert len(norm["pre_expect"]) == 1 and len(norm["final_expect"]) == 1

    for forbidden in ("session", "open", "save", "task", "batch"):
        try:
            task.validate_plan({"steps": [{"args": [forbidden]}]})
        except Exception as e:  # noqa: BLE001
            assert "forbidden" in str(e)
        else:
            raise AssertionError(f"forbidden step command accepted: {forbidden}")

    try:
        task.validate_plan({"steps": [{"args": []}]})
    except Exception:
        pass
    else:
        raise AssertionError("empty step args accepted")

    try:
        verify.check_expectations(result, [{"path": "ok", "op": "bogus", "value": True}])
    except Exception:
        pass
    else:
        raise AssertionError("bogus expectation op accepted")

    print("TASK_OFFLINE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
