# -*- coding: utf-8 -*-
"""Transactional task runner: preflight -> steps -> assertions -> save -> reopen -> publish.

Plan file (JSON, UTF-8 / UTF-8 BOM accepted)::

    {
      "name": "draw and verify",
      "input": "input.dwg",
      "output": "output.dwg",
      "pre_expect": [
        {"path": "entity_count", "op": "gte", "value": 1}
      ],
      "steps": [
        {"name": "draw line",
         "args": ["draw", "line", "--from", "0,0", "--to", "10,0", "--layer", "TEST"],
         "expect": [{"path": "handle", "op": "exists"}],
         "state_expect": [{"path": "layer_entity_counts.TEST", "op": "gte", "value": 1}]}
      ],
      "final_expect": [
        {"path": "layer_entity_counts.TEST", "op": "eq", "value": 1}
      ]
    }

Guarantees for file-based tasks:
* The input file is opened via `open` (which works on an internal copy), so edits
  never touch the input until the final publish step.
* The output file is written only after every step succeeds, the drawing is saved
  to a staging DWG, the staging file is reopened, and its snapshot matches the
  pre-save snapshot.  Any failure leaves the original output untouched.
* Lifecycle commands (`session`, `open`, `save`, `task`, `batch`) are
  rejected inside plan steps; the runner owns those operations.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

from . import live, session, verify
from .util import CliError, fail, file_sha256, ok, runtime_dir, runtime_lock

FORBIDDEN_STEP_COMMANDS = {"task", "session", "open", "save", "batch"}


def _load_plan(plan_path) -> tuple[Path, dict]:
    p = Path(str(plan_path)).expanduser().resolve()
    if not p.is_file():
        raise CliError(f"plan file not found: {p}")
    try:
        plan = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        raise CliError(f"plan JSON parse failed: {e}")
    if not isinstance(plan, dict):
        raise CliError("plan root must be a JSON object")
    return p, plan


def validate_plan(plan: dict) -> dict:
    """Normalize and validate plan structure without touching CASS or files."""
    if not isinstance(plan, dict):
        raise CliError("plan root must be a JSON object")
    steps = plan.get("steps")
    if not isinstance(steps, list):
        raise CliError("plan.steps must be a JSON array")
    norm_steps = []
    for i, st in enumerate(steps):
        if not isinstance(st, dict):
            raise CliError(f"steps[{i}] must be an object")
        args = st.get("args")
        if not isinstance(args, list) or not args:
            raise CliError(f"steps[{i}].args must be a non-empty array")
        for j, a in enumerate(args):
            if a is None or isinstance(a, (bool, dict, list)):
                raise CliError(f"steps[{i}].args[{j}] must be a string or number")
        args = [str(a) for a in args]
        if args[0].startswith("-"):
            raise CliError(f"steps[{i}].args must start with a subcommand, got {args[0]!r}")
        if args[0] in FORBIDDEN_STEP_COMMANDS:
            raise CliError(
                f"steps[{i}] uses forbidden lifecycle command {args[0]!r}; "
                "the task runner owns session/open/save operations"
            )
        norm_steps.append({
            "name": str(st.get("name") or f"step-{i + 1}: {args[0]}"),
            "args": args,
            "expect": verify.normalize_expectations(st.get("expect")),
            "state_expect": verify.normalize_expectations(st.get("state_expect")),
        })
    return {
        "name": str(plan.get("name") or "task"),
        "steps": norm_steps,
        "pre_expect": verify.normalize_expectations(plan.get("pre_expect")),
        "post_expect": verify.normalize_expectations(plan.get("post_expect")),
        "final_expect": verify.normalize_expectations(plan.get("final_expect")),
    }


def _resolve_path(value, base: Path) -> Path:
    p = Path(str(value)).expanduser()
    if not p.is_absolute():
        p = base / p
    return p.resolve()


def _resolve_plan_paths(plan_path: Path, plan: dict, input_override=None, output_override=None) -> tuple[Path, Path]:
    base = plan_path.parent
    in_raw = input_override if input_override is not None else plan.get("input")
    out_raw = output_override if output_override is not None else plan.get("output")
    if not in_raw:
        raise CliError("task input is missing (set plan.input or pass --input)")
    if not out_raw:
        raise CliError("task output is missing (set plan.output or pass --output)")
    input_p = _resolve_path(in_raw, Path.cwd() if input_override is not None else base)
    output_p = _resolve_path(out_raw, Path.cwd() if output_override is not None else base)
    if not input_p.is_file():
        raise CliError(f"input file not found: {input_p}")
    if output_p.exists() and not output_p.is_file():
        raise CliError(f"output path is not a file: {output_p}")
    if output_p.suffix.lower() != ".dwg":
        raise CliError("task output must end with .dwg")
    return input_p, output_p


def _invoke(argv: list[str]) -> dict:
    """Run one casscli argument vector in-process and return its JSON result."""
    from . import cli as cli_mod

    parser = cli_mod.build_parser()
    try:
        ns = parser.parse_args([str(x) for x in argv])
        return cli_mod._run(ns)
    except SystemExit as e:
        return fail(f"bad step arguments (exit {e.code})", argv=argv)
    except CliError as e:
        return fail(str(e), argv=argv)
    except Exception as e:  # noqa: BLE001
        return fail(f"{type(e).__name__}: {e}", argv=argv)


def _write_evidence(path: Path, evidence: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def validate_command(plan_path, input_override=None, output_override=None) -> dict:
    p_path, plan = _load_plan(plan_path)
    norm = validate_plan(plan)
    info = {
        "ok": True,
        "plan": str(p_path),
        "name": norm["name"],
        "step_count": len(norm["steps"]),
        "steps": [{"name": s["name"], "args": s["args"],
                   "expect": len(s["expect"]), "state_expect": len(s["state_expect"])}
                  for s in norm["steps"]],
        "pre_expect_count": len(norm["pre_expect"]),
        "post_expect_count": len(norm["post_expect"]),
        "final_expect_count": len(norm["final_expect"]),
    }
    try:
        input_p, output_p = _resolve_plan_paths(p_path, plan, input_override, output_override)
        info["input"] = str(input_p)
        info["input_exists"] = input_p.is_file()
        info["output"] = str(output_p)
        info["output_exists"] = output_p.exists()
    except CliError as e:
        info["path_note"] = str(e)
    return info


def _execute(norm: dict, input_p: Path, output_p: Path, timeout: float,
             session_timeout: float, evidence: dict, task_id: str, td: Path,
             force_open: bool = False) -> dict:
    staging = td / "result.dwg"

    def abort(message: str, **extra) -> dict:
        return fail(message, input=str(input_p), output=str(output_p), **extra)

    ens = session.ensure(timeout=session_timeout)
    evidence["session"] = ens
    if not ens.get("ok"):
        return abort("CASS session is not ready", session=ens)

    # Never silently discard unsaved edits in the currently active drawing.
    st = live.status(timeout=min(timeout, 20.0))
    evidence["active_before"] = st
    if not st.get("ok"):
        return abort("could not read the active drawing state before opening input", state=st)
    try:
        dbmod_before = int(st.get("dbmod", "0"))
    except (TypeError, ValueError):
        dbmod_before = None
    if dbmod_before is not None and (dbmod_before & 3) != 0 and not force_open:
        return abort(
            "active drawing has unsaved edits; save it or pass --force-open to discard them "
            "before this task opens its input copy",
            active=st,
        )

    op = _invoke(["open", str(input_p), "--force", "--timeout", str(timeout)])
    evidence["open"] = op
    if not op.get("ok"):
        return abort("input drawing did not open", open=op)
    evidence["opened"] = True

    pre = verify.snapshot(timeout=timeout)
    evidence["pre_snapshot"] = pre
    if not pre.get("ok"):
        return abort("initial snapshot failed", snapshot=pre)
    staged_name = Path(str(op.get("staged", ""))).name
    if staged_name and pre.get("drawing_name") and str(pre["drawing_name"]).lower() != staged_name.lower():
        return abort(
            "active document does not match the opened input copy",
            expected_document=staged_name,
            snapshot_document=pre.get("drawing_name"),
        )
    pre_fail = verify.check_expectations(pre, norm["pre_expect"])
    if pre_fail:
        return abort("pre_expect failed", expectations=pre_fail, snapshot=verify.snapshot_summary(pre))

    step_records = []
    for i, stp in enumerate(norm["steps"]):
        sr = _invoke(stp["args"])
        rec = {"i": i, "name": stp["name"], "args": stp["args"],
               "ok": bool(sr.get("ok")), "result": sr}
        step_records.append(rec)
        evidence["steps"] = step_records
        if not sr.get("ok"):
            return abort(f"step failed: {stp['name']}", failed_step=i, steps=step_records)
        exp_fail = verify.check_expectations(sr, stp["expect"])
        if exp_fail:
            rec["expect_failures"] = exp_fail
            return abort(f"step expectation failed: {stp['name']}", failed_step=i, steps=step_records)
        if stp["state_expect"]:
            ds = verify.snapshot(timeout=timeout)
            rec["state_snapshot"] = verify.snapshot_summary(ds)
            if not ds.get("ok"):
                return abort(f"state snapshot failed after step: {stp['name']}",
                             failed_step=i, steps=step_records, snapshot=ds)
            sexp_fail = verify.check_expectations(ds, stp["state_expect"])
            if sexp_fail:
                rec["state_expect_failures"] = sexp_fail
                return abort(f"state_expect failed after step: {stp['name']}",
                             failed_step=i, steps=step_records)

    post = verify.snapshot(timeout=timeout)
    evidence["post_snapshot"] = post
    if not post.get("ok"):
        return abort("post-run snapshot failed", snapshot=post)
    post_fail = verify.check_expectations(post, norm["post_expect"])
    if post_fail:
        return abort("post_expect failed", expectations=post_fail, snapshot=verify.snapshot_summary(post))

    sv = live.save_drawing(str(staging), timeout=timeout, backup=False)
    evidence["save_staging"] = sv
    if not sv.get("ok"):
        return abort("save to staging DWG failed", save=sv)
    if not staging.is_file() or staging.stat().st_size == 0:
        return abort("staging DWG was not written", save=sv)

    ro = _invoke(["open", str(staging), "--force", "--timeout", str(timeout)])
    evidence["reopen"] = ro
    if not ro.get("ok"):
        return abort("saved staging DWG did not reopen", reopen=ro)

    verified = verify.snapshot(timeout=timeout)
    evidence["verified_snapshot"] = verified
    if not verified.get("ok"):
        return abort("snapshot after reopen failed", snapshot=verified)
    diffs = verify.compare_snapshots(post, verified)
    evidence["snapshot_diff"] = diffs
    if diffs:
        return abort(
            "saved file round-trip verification failed",
            snapshot_diff=diffs,
            before=verify.snapshot_summary(post),
            after=verify.snapshot_summary(verified),
        )
    final_fail = verify.check_expectations(verified, norm["final_expect"])
    if final_fail:
        return abort("final_expect failed", expectations=final_fail,
                     snapshot=verify.snapshot_summary(verified))

    # Publish: same-directory temp + atomic replace.  An existing output gets a
    # timestamped backup first; staging has already been reopened and verified.
    output_p.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if output_p.exists():
        backup = output_p.with_name(
            output_p.name + f".bak.{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        )
        shutil.copy2(output_p, backup)
    tmp = output_p.with_name(output_p.name + f".task-{os.getpid()}.tmp")
    shutil.copy2(staging, tmp)
    os.replace(tmp, output_p)
    out_sha = file_sha256(output_p)
    stage_sha = file_sha256(staging)
    evidence["publish"] = {
        "output": str(output_p),
        "bytes": output_p.stat().st_size,
        "sha256": out_sha,
        "staging_sha256": stage_sha,
        "backup": str(backup) if backup else None,
    }
    evidence["published"] = True
    if out_sha != stage_sha:
        if backup and backup.is_file():
            shutil.copy2(backup, output_p)
        return abort("published output hash does not match verified staging DWG",
                     expected=stage_sha, actual=out_sha)
    return ok({
        "input": str(input_p),
        "output": str(output_p),
        "bytes": output_p.stat().st_size,
        "sha256": out_sha,
        "backup": str(backup) if backup else None,
        "steps": step_records,
        "snapshots": {
            "pre": verify.snapshot_summary(pre),
            "post": verify.snapshot_summary(post),
            "verified": verify.snapshot_summary(verified),
        },
        "snapshot_diff": [],
        "session": ens,
        "staging": str(staging),
    })


def run_plan(plan_path, input_override=None, output_override=None, timeout: float = 90.0,
             session_timeout: float = 150.0, force_open: bool = False,
             restore_live: bool = True, keep_work: bool = False) -> dict:
    started = time.time()
    try:
        p_path, plan = _load_plan(plan_path)
        norm = validate_plan(plan)
        input_p, output_p = _resolve_plan_paths(p_path, plan, input_override, output_override)
    except CliError as e:
        return fail(str(e))

    task_id = f"task-{time.time():016.6f}-{os.getpid()}"
    td = runtime_dir() / "work" / task_id
    td.mkdir(parents=True, exist_ok=True)
    evidence_path = td / "evidence.json"
    evidence = {
        "task_id": task_id,
        "plan": str(p_path),
        "plan_name": norm["name"],
        "input": str(input_p),
        "output": str(output_p),
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "force_open": bool(force_open),
        "opened": False,
        "published": False,
        "steps": [],
        "status": "running",
    }

    result = None
    try:
        with runtime_lock():
            result = _execute(
                norm, input_p, output_p, timeout, session_timeout, evidence,
                task_id, td, force_open=force_open,
            )
    except CliError as e:
        result = fail(str(e), input=str(input_p), output=str(output_p))
    except Exception as e:  # noqa: BLE001
        result = fail(f"{type(e).__name__}: {e}", input=str(input_p), output=str(output_p))

    # Best-effort restore of the live document to a clean copy of the input
    # after a failed task.  The file-level transaction already protected the
    # output; this also returns the active CASS document to the input baseline.
    if not result.get("ok") and evidence.get("opened") and not evidence.get("published") and restore_live:
        try:
            rr = _invoke(["open", str(input_p), "--force", "--timeout", str(min(timeout, 30.0))])
        except Exception as e:  # noqa: BLE001
            rr = fail(f"live restore failed: {type(e).__name__}: {e}")
        result["live_restore"] = rr
        evidence["live_restore"] = rr

    if result.get("ok"):
        evidence["status"] = "success"
        evidence["published"] = True
    else:
        evidence["status"] = "failed"
        evidence["error"] = result.get("error")
        evidence["failure"] = result
    evidence["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    evidence["seconds"] = round(time.time() - started, 2)
    try:
        _write_evidence(evidence_path, evidence)
    except Exception as e:  # noqa: BLE001
        result.setdefault("evidence_error", f"{type(e).__name__}: {e}")

    result.setdefault("task_id", task_id)
    result.setdefault("input", str(input_p))
    result.setdefault("output", str(output_p))
    result.setdefault("work_dir", str(td))
    result.setdefault("evidence_path", str(evidence_path))
    result.setdefault("seconds", evidence["seconds"])

    # Default cleanup: remove the staging DWG after a successful publish; keep
    # evidence.json.  --keep-work preserves staging too; failures preserve it
    # for diagnosis.
    if not keep_work and result.get("ok"):
        try:
            (td / "result.dwg").unlink(missing_ok=True)
            temp = output_p.with_name(output_p.name + f".task-{os.getpid()}.tmp")
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    return result

