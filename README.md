# casscli

English | [简体中文](README.zh-CN.md)

`casscli` is an agent-friendly command-line bridge for AutoCAD 2016 and Southern CASS 10.1 on Windows. Every subcommand emits one JSON object by default, so scripts and agents can drive CAD/CASS operations without clicking menus or panels.

This public export contains only the generic automation layer. It excludes local paths, user-specific configuration, sample drawings, runtime artifacts, and internal notes.

> **Disclaimer**: `casscli` is an unofficial community project and is not affiliated with, endorsed by, or sponsored by Autodesk or the vendor of Southern CASS. It ships no license or activation capability and does not provide, patch, or bypass licensing for any third-party software. Use it only with properly licensed software and in compliance with applicable laws and the upstream license terms.

## Two execution layers

- **Offline layer** (`casscli/offline.py`): DXF inspection, text listing, PNG rendering, hashing, and DWG/DXF conversion through ODA File Converter. It does not need CASS to be running.
- **Live layer** (`casscli/live.py`): drives a running AutoCAD/CASS session already present on the machine through AutoLISP job files, focus-free window messages, COM, and UI automation. It can open/save DWG files directly without a format conversion step.

The built-in task layer uses the live layer: preflight → steps with expectations → save to staging → reopen and verify snapshots → atomic publish. Failed tasks leave the previous output untouched.

## Requirements

- Windows 10/11 x64
- Python 3.10 or newer
- AutoCAD 2016 + Southern CASS 10.1 installed and able to start on the target machine. The CLI uses that local installation as-is and performs no activation or license checks.
- [ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter) for offline DWG/DXF conversion
- Python packages listed in `pyproject.toml`

## Installation

From the repository root:

```powershell
python -m pip install -e .
python -m casscli --help
```

Or use the launcher without installing:

```bat
bin\casscli.cmd --help
```

`bin\casscli.cmd` uses `python` from `PATH`. Set `CADCLI_PYTHON` to another interpreter when required.

## Configuration

Environment variables are the primary way to point the CLI at local installations. Generic defaults avoid hard-coded machine paths.

| Variable | Purpose | Default / resolution |
|---|---|---|
| `CADCLI_RUNTIME` | Runtime directory for job files, work files, and lock files | `%TEMP%\casscli_rt` |
| `CASS_HOME` | CASS installation directory | `%ProgramFiles%\Cass10.1 For AutoCAD2016` |
| `ACAD_EXE` | Full path to `acad.exe` | CASS sibling `AutoCAD 2016\acad.exe`, then `%ProgramFiles%\Autodesk\AutoCAD 2016\acad.exe` |
| `ODA_FILE_CONVERTER` | Full path to `ODAFileConverter.exe` | `ODAFileConverter` on `PATH`, then `%ProgramFiles%\ODA\ODAFileConverter\ODAFileConverter.exe` |
| `CADCLI_PYTHON` | Python used by `bin\casscli.cmd` | `python` |

Per-invocation overrides are available as global options: `--runtime`, `--cass-home`, and `--oda`. The runtime path is passed to CASS/LISP job loaders; use an ASCII path when possible.

## Quick start

```powershell
casscli doctor
casscli session ensure --timeout 150
casscli open "C:\path\to\drawing.dwg"
casscli status
casscli snapshot
casscli save --as "C:\path\to\result.dwg"
casscli session stop --timeout 30
```

The offline commands are ordinary file operations:

```powershell
casscli inspect "C:\path\to\drawing.dxf"
casscli texts "C:\path\to\drawing.dxf" --limit 50
casscli render "C:\path\to\drawing.dxf" --out "C:\path\to\preview.png"
casscli convert "C:\path\to\input.dwg" "C:\path\to\output.dxf" --to DXF
casscli hash "C:\path\to\file.dwg"
```

## Live session behavior

The live layer does not detect, validate, or activate CASS licenses, and the CLI itself does not contact Autodesk for authorization. `session ensure` reuses an already running CASS session when its AutoLISP bridge answers; otherwise it starts the installed `acad.exe` with the `Cass10.1` profile and waits for the bridge. The CLI does not patch or modify the CASS installation. A machine whose CASS installation already starts and accepts commands is used directly, including installations where the local activation has been handled outside this CLI.

## Command groups

Run `casscli <command> --help` for the argument list of a command.

- **Environment and session**: `doctor`, `live-doctor`, `session start|stop|status|ensure|heal`
- **Live query and control**: `ping`, `status`, `info`, `snapshot`, `command`, `eval`, `run-script`, `open`, `save`, `shot`, `plot`
- **Drawing and data operations**: `draw`, `feature`, `entities`, `layer`, `topo`, `tfzs`, `panel`
- **GUI automation**: `catalog`, `menu`, `prompt`, `answer`, `wait-idle`, `dialogs`, `dialog-controls`, `dialog-fill`, `dialog-click`, `dialog-cancel`, `drive`
- **Batch and transactions**: `batch`, `task validate`, `task run`
- **Offline**: `inspect`, `texts`, `render`, `convert`, `hash`

## Transaction tasks

A transaction plan is a JSON object with `input`, `output`, and ordered `steps`. Steps are standard casscli argument arrays and can be checked with `expect` and `state_expect`. Top-level `pre_expect`, `post_expect`, and `final_expect` add checks around the whole transaction.

```powershell
casscli task validate --plan examples\task_draw_line.json
casscli task run --plan examples\task_draw_line.json --input input.dwg --output result.dwg
```

Lifecycle commands (`session`, `open`, `save`, `task`, `batch`) are rejected inside plan steps; the transaction runner owns those operations. Example: `examples/task_draw_line.json`.

## Tests

The public export includes offline tests that generate their own temporary data:

```powershell
python tests/test_task_offline.py
python tests/test_offline.py
```

Live CASS tests depend on the local AutoCAD/CASS installation and are intentionally not included in this generic export.

## Repository layout

```text
casscli/          Python package: offline, live, session, task, verify, GUI helpers
bin/              Windows launcher
examples/         Generic transaction plan example
tests/            Self-contained offline tests
.github/          CI workflow running the offline tests on Windows
pyproject.toml    Package metadata and dependencies
LICENSE           Apache License 2.0
```

## License

Licensed under the [Apache License, Version 2.0](LICENSE).

AutoCAD is a trademark of Autodesk, Inc. Southern CASS is a trademark of its respective owner. All other trademarks are the property of their respective owners.
