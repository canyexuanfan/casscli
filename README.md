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
- Optional model-map extra: `numpy` and `opencv-python` via `pip install -e ".[map]"` for DOM/DSM export and feature detection

## Installation

From the repository root:

```powershell
python -m pip install -e .
python -m casscli --help
```

For the model map pipeline, install the optional extra:

```powershell
python -m pip install -e ".[map]"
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

`session start` and `session ensure` accept `--mode desktop|isolated`. `isolated` creates a dedicated hidden Windows desktop (`CreateDesktopW`), launches `acad.exe` on it and switches the CLI thread to that desktop. Later CLI invocations using the same runtime directory automatically re-attach to the saved desktop, and `session stop` clears the saved state. `session status` reports `session_mode`, `desktop` and `window_desktop`.

## CASS3D native bridge

The `cass3d` commands talk to the CASS3D module inside the running CASS process
through a small localhost-only bridge daemon. No panel clicks or mouse input are
used. Two modes are supported:

- **managed**: `start` and `open` create and own a native 3D model object; `open` loads the model.
- **attached**: `attach` reuses the model object of a model already opened in the
  CASS3D panel; height queries are marshaled to the CASS main thread.

```powershell
pip install "casscli[cass3d]"
casscli cass3d start                          # managed mode, starts CASS if needed
casscli cass3d open --path "C:\path\to\Production_2\metadata.xml"
casscli cass3d get-z --xy 500000,3000000 --xy 500010,3000010
casscli cass3d attach                         # auto-select first live CASS3D panel
casscli cass3d attach --index 0                # choose a candidate when several panels exist
casscli cass3d attach --context 0x1234
casscli cass3d attach --vtable-rva 0x000000        # only for a differently compiled CASS3D build
casscli cass3d profile --path "X1,Y1;X2,Y2" --step 5 --draw
casscli cass3d line3d --path "X1,Y1;X2,Y2" --step 2 --closed
casscli cass3d contour --window "X1,Y1,X2,Y2" --interval 2 --grid 2 --draw
casscli cass3d contour --window "X1,Y1,X2,Y2" --interval 2 --grid 2 --cass --draw --intermediate --labels
casscli cass3d stop
```

`open` accepts a ContextCapture production `metadata.xml`; OSGB loading is asynchronous, so
it waits 20 seconds by default before returning (`--wait` overrides this). `get-z` expects
absolute coordinates in the model's SRS. `profile` returns (station, x, y, z) samples;
`line3d` and `contour --draw` create 3D polylines through the native AutoCAD `3DPOLY`
command. `contour` without `--cass` draws generic 3D polylines on `--layer`. With
`--cass --draw`, it creates CASS feature-coded LWPOLYLINEs using native model levels:
`201101` first, `201102` index (`--index-every`, default 5) and `201103` intermediate
(`--intermediate`), using the layer/linetype/width from `WORK.def` with SOUTH XData and
elevation. `--labels` adds TEXT labels on `--label-layer` (default `ZJ`, height
`--label-height`).

`attach` locates the model opened in the CASS3D panel; when several instances are present
it returns the candidate list and selects `--index` (default 0) or `--context`. Locating an
instance can take tens of seconds, and queries to an attached instance are executed on the
CASS main thread. The bridge leaves the CASS installation unchanged. `--vtable-rva` accepts a
decimal or `0x`-prefixed offset and is only needed when the installed CASS3D is a different
build than the default one; `--context` and `--vtable-rva` can be combined.

## Model map pipeline

The optional `map` extra adds an offline, rule-driven map pipeline on top of ContextCapture
**Production_3** mesh tiles. Rules are data, not CLI code: profiles live in
`cassmap/profiles/` and are loaded and validated by `cassmap.rules`; pass `--rules` or
`--extraction` to use your own. CASS feature layers, point symbols and widths still come
from the installation's `WORK.def` and are referenced by feature code.

| Profile | Purpose |
|---|---|
| `cass10.1.json` | Combined detection parameters and drawing rules |
| `drawing_cass10.1.json` | Drawing rules only, with synthetic labels (`房屋1`, `道路1`, ...) for QA and debugging |
| `drawing_production_3d_v1.json` | Production drawing rules: feature codes, geometry and closure only, no synthetic labels |
| `extraction_cass10.1.json` | Extraction thresholds only: DOM resolution, building wall-plane reconstruction, road and manhole detector parameters |

```powershell
python -m pip install -e ".[map]"

# Validate drawing and extraction profiles (optionally against WORK.def)
casscli map rules validate --file cassmap/profiles/drawing_production_3d_v1.json --check-cass
casscli map rules validate-extraction --file cassmap/profiles/extraction_cass10.1.json

# Render georeferenced DOM + DSM from a Production_3 / Data directory
casscli map dom --model "D:\models\Production_3" --out "D:\map\dom" --resolution 0.2
casscli map dom --model "D:\models\Production_3" --out "D:\map\crop" `
  --resolution 0.05 --cols 0-1 --rows 0-1 --bbox "500000,3000000,500050,3000050" `
  --texture-mode true

# Detect building / road / manhole candidates
casscli map extract --dom "D:\map\dom" --out "D:\map\features.json" `
  --rules cassmap/profiles/drawing_production_3d_v1.json `
  --extraction cassmap/profiles/extraction_cass10.1.json --kinds building,road,manhole

# Optionally replace the DSM with native CASS3D getZ samples (requires the cass3d bridge)
casscli map native-dsm --dom "D:\map\dom" --out "D:\map\native-dsm" --model "D:\models\metadata.xml"

# Draw feature JSON into the active CASS session (or dry-run the plan)
casscli map draw --features "D:\map\features.json" --rules cassmap/profiles/drawing_production_3d_v1.json --dry-run
casscli map draw --features "D:\map\features.json" --rules cassmap/profiles/drawing_production_3d_v1.json --save "D:\map\result.dwg"
```

`map dom` writes `dom.png`, `dom_valid.png`, `dom.pgw`, `dom.json`, `dsm.npy`,
`dsm_preview.png`, `dsm.pgw`, `dsm.json`, and `manifest.json`; world files follow the
pixel-centre convention. `map extract` detects candidates heuristically:

- **building**: roof mask segmentation followed by boundary regularisation and optional
  wall-plane fitting from vertical mesh triangles, including inner rings (courtyard holes);
  fitted footprints report `wall_plane` status, fallback edges and hole counts, and the
  building geometry carries `holes` when an inner ring exists
- **road**: asphalt colour/height segmentation, skeletonisation, pruning and loop/colour
  guards to produce connected centrelines
- **manhole**: Hough circle candidates filtered by surface and pavement context

Results carry confidence and evidence; review candidates before survey use. `map draw`
honours `holes` by writing inner rings as closed polylines of the same feature code, and
calls the active CASS session through the same native feature helpers used by
`casscli feature` and `casscli draw`. `map native-dsm` samples native CASS3D `getZ` on the DOM
pixel-centre grid and republishes the DSM package with provenance recorded in the manifest.

## Command groups

Run `casscli <command> --help` for the argument list of a command.

- **Environment and session**: `doctor`, `live-doctor`, `session start|stop|status|ensure|heal`
- **Live query and control**: `ping`, `status`, `info`, `snapshot`, `command`, `eval`, `run-script`, `open`, `save`, `shot`, `plot`
- **Drawing and data operations**: `draw`, `feature`, `entities`, `layer`, `topo`, `tfzs`, `panel show|open|categories|texts|windows|controls|click-control|select-category|click|scroll`
- **CASS3D native bridge**: `cass3d start|status|open|attach|close-model|get-z|profile|contour|line3d|stop` (requires the optional `cass3d` extra)
- **Model map pipeline**: `map rules validate|validate-extraction|show`, `map dom`, `map extract`, `map native-dsm`, `map draw` (optional `map` extra)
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
python tests/test_map_rules_offline.py
python tests/test_map_dom_offline.py
python tests/test_map_detect_offline.py
python tests/test_map_road_offline.py
python tests/test_map_manhole_offline.py
python tests/test_map_draw_offline.py
python tests/test_map_building_regularize_offline.py
python tests/test_map_building_wallfit_offline.py
python tests/test_map_manhole_guard_offline.py
python tests/test_map_native_dsm_offline.py
python tests/test_map_road_color_filter_offline.py
python tests/test_map_road_loop_offline.py
python tests/test_map_wallplane_offline.py
```

Live CASS tests depend on the local AutoCAD/CASS installation and are intentionally not included in this generic export.

## Repository layout

```text
casscli/          Python package: offline, live, session, task, verify, GUI helpers
cassmap/          Domain package: map rules, DOM/DSM, feature detection, CASS writing
cassmap/detect/   Building regularisation, wall-plane fitting, road and manhole detectors
skills/           Agent skill (cass-map-producer) orchestrating the map pipeline
docs/             Design notes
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
