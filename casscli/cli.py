# -*- coding: utf-8 -*-
"""casscli entry point.

Agent-friendly: every subcommand prints one JSON object (use --plain for text).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__, cass3d, catalog, entities, geometry, live, offline, panel, session, task, topo, ui, verify
from .util import CliError, emit, fail


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="casscli",
        description="CLI bridge for AutoCAD 2016 + Southern CASS 10.1",
    )
    p.add_argument("--version", action="version", version=f"casscli {__version__}")
    p.add_argument("--plain", action="store_true", help="human summary instead of JSON")
    p.add_argument("--runtime", help="override runtime dir (env CADCLI_RUNTIME; default: temp dir/casscli_rt)")
    p.add_argument("--cass-home", help="override CASS install dir")
    p.add_argument("--oda", help="override ODAFileConverter.exe path")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, **kw):
        sp = sub.add_parser(name, **kw)
        return sp

    add("doctor", help="offline + live environment report")

    sp = add("inspect", help="offline: entity/layer/extents summary")
    sp.add_argument("file")
    sp.add_argument("--max-texts", type=int, default=20)

    sp = add("texts", help="offline: dump TEXT/MTEXT items")
    sp.add_argument("file")
    sp.add_argument("--limit", type=int, default=200)

    sp = add("render", help="offline: render model space to PNG")
    sp.add_argument("file")
    sp.add_argument("--out", required=True)
    sp.add_argument("--dpi", type=int, default=120)

    sp = add("convert", help="offline: DWG<->DXF through ODA File Converter")
    sp.add_argument("input")
    sp.add_argument("output")
    sp.add_argument("--to", choices=["DXF", "DWG", "dxf", "dwg"], default="DXF")
    sp.add_argument("--version", default="ACAD2010")

    sp = add("hash", help="offline: sha256 of a file")
    sp.add_argument("file")

    # live commands (no install needed: the LISP job runner is injected per call)
    add("live-doctor", help="live: probe CASS window / MDIClient trigger / COM")

    sp = add("ping", help="live: AutoLISP job ping")
    sp.add_argument("--timeout", type=float, default=20)

    sp = add("status", help="live: active drawing / layer / sysvars")
    sp.add_argument("--timeout", type=float, default=20)

    sp = add("info", help="live: status + lightweight entity counts if available")
    sp.add_argument("--timeout", type=float, default=20)

    sp = add("snapshot", help="live: entity/type/layer/XData/extent state fingerprint for verification")
    sp.add_argument("--timeout", type=float, default=60)

    sp = add("command", help="live: send a raw AutoCAD/CASS command string")
    sp.add_argument("text")
    sp.add_argument("--timeout", type=float, default=60)
    sp.add_argument("--no-focus", action="store_true")

    sp = add("eval", help="live: execute AutoLISP code inside CASS (file-based)")
    sp.add_argument("--file", help="LISP file to execute")
    sp.add_argument("-c", "--code", help="inline AutoLISP code")
    sp.add_argument("--timeout", type=float, default=60)

    sp = add("run-script", help="live: run a .scr script file in CASS")
    sp.add_argument("file")
    sp.add_argument("--timeout", type=float, default=60)

    sp = add("open", help="live: open a drawing (staged through ASCII temp path)")
    sp.add_argument("file")
    sp.add_argument("--force", action="store_true", help="discard unsaved changes if DBMOD != 0")
    sp.add_argument("--timeout", type=float, default=90)

    sp = add("save", help="live: save current drawing, optionally Save As")
    sp.add_argument("--as", dest="dest")
    sp.add_argument("--no-backup", action="store_true")
    sp.add_argument("--timeout", type=float, default=60)

    sp = add("shot", help="live: save a PNG screenshot of the current view")
    sp.add_argument("--out", required=True)
    sp.add_argument("--no-zoom-extents", action="store_true")
    sp.add_argument("--viewport", action="store_true",
                    help="capture only the MDIClient drawing area (no ribbon/palettes)")
    sp.add_argument("--timeout", type=float, default=40)

    sp = add("plot", help="live: plot the active drawing to PDF (DWG To PDF.pc3)")
    sp.add_argument("--pdf", required=True)
    sp.add_argument("--layout", default="Model")
    sp.add_argument("--preset", choices=list(live.PLOT_PRESETS))
    sp.add_argument("--pc3", default="DWG To PDF.pc3")
    sp.add_argument("--media", help="canonical media name, e.g. ISO_full_bleed_A2_(594.00_x_420.00_MM)")
    sp.add_argument("--window", help="plot window x1,y1,x2,y2 in drawing units (default: drawing extents)")
    sp.add_argument("--scale", help="custom scale paper:drawing, e.g. 2:1 or 1:500")
    sp.add_argument("--origin", help="plot origin x,y in mm")
    sp.add_argument("--center", dest="center", action="store_true", default=None)
    sp.add_argument("--no-center", dest="center", action="store_false")
    sp.add_argument("--rotation", type=int, choices=[0, 90, 180, 270])
    sp.add_argument("--style-sheet", help="plot style table (.ctb/.stb)")
    sp.add_argument("--timeout", type=float, default=180)

    sp = add("tfzs", help="live: draw a CASS frame through the TFZS dialog")
    sp.add_argument("--mode", choices=["std50x40", "std50x50", "any", "tilted"], default="any")
    sp.add_argument("--title", help="图名")
    sp.add_argument("--width-dm", type=float, help="横向 (分米)")
    sp.add_argument("--height-dm", type=float, help="纵向 (分米)")
    sp.add_argument("--east", type=float, help="左下角坐标 东")
    sp.add_argument("--north", type=float, help="左下角坐标 北")
    sp.add_argument("--scale", type=float, help="绘图比例尺 (e.g. 500)")
    sp.add_argument("--rounding", choices=["none", "sheet", "ten", "meter"], default="none")
    sp.add_argument("--delete-outside", action="store_true")
    sp.add_argument("--crosshair-round", action="store_true")
    sp.add_argument("--strip-band", action="store_true")
    sp.add_argument("--staff", action="append", metavar="LABEL=VALUE",
                    help="测量员/绘图员/检查员/审核员=姓名 (repeatable)")
    sp.add_argument("--p1", help="tilted mode: x,y first point defining the angle")
    sp.add_argument("--p2", help="tilted mode: x,y second point defining the angle")
    sp.add_argument("--timeout", type=float, default=120)

    # ---- generic GUI-to-agent layer ----
    sp = add("catalog", help="list/search all CASS+AutoCAD menu commands from ACAD.cuix")
    sp.add_argument("--search", "-s", default="")
    sp.add_argument("--kind", choices=["simple", "semi", "diesel", "ctrl"])
    sp.add_argument("--limit", type=int, default=50)
    sp.add_argument("--all", action="store_true")

    sp = add("menu", help="run a menu macro by its menu name (catalog-resolved)")
    sp.add_argument("name")
    sp.add_argument("--wait", type=float, default=0.5)

    add("prompt", help="read the active CASS command-line prompt (UIA)")
    sp = add("answer", help="answer the current prompt (no leading ESC)")
    sp.add_argument("text", nargs="?", default="")
    sp.add_argument("--wait", type=float, default=0.3)

    sp = add("wait-idle", help="wait until the command line is idle and no modal dialog is open")
    sp.add_argument("--timeout", type=float, default=30)

    add("dialogs", help="list visible modal dialogs of the CASS process")

    sp = add("dialog-controls", help="enumerate controls of a dialog (labels/values/states)")
    sp.add_argument("--title")
    sp.add_argument("--handle", type=int)

    sp = add("dialog-fill", help="fill edits / toggle checks / select radios by label")
    sp.add_argument("--title")
    sp.add_argument("--handle", type=int)
    sp.add_argument("--field", action="append", metavar="LABEL=VALUE", default=[])
    sp.add_argument("--check", action="append", metavar="LABEL=true|false", default=[])
    sp.add_argument("--radio", action="append", metavar="LABEL", default=[])

    sp = add("dialog-click", help="click a dialog button by label")
    sp.add_argument("--title")
    sp.add_argument("--handle", type=int)
    sp.add_argument("--button", default="确认")

    sp = add("dialog-cancel", help="click the cancel button")
    sp.add_argument("--title")
    sp.add_argument("--handle", type=int)

    sp = add("drive", help="run a JSON list of GUI automation steps")
    sp.add_argument("--file", help="JSON flow file")
    sp.add_argument("-e", "--eval", dest="inline", help="inline JSON steps")
    sp.add_argument("--timeout", type=float, default=30)

    # ---- coordinate / geometry operations ----
    sp = add("snap", help="live: nearest geometric snap point to a coordinate (drawing units)")
    sp.add_argument("--point", required=True, help="query coordinate x,y")
    sp.add_argument("--modes", default="end,mid,ins,cen,vert,quad,nea",
                    help="comma list of end,mid,ins,cen,vert,quad,nea")
    sp.add_argument("--tol", type=float, default=1.0, help="search tolerance in drawing units")
    sp.add_argument("--layer", help="only snap to entities on this layer")
    sp.add_argument("--timeout", type=float, default=60)

    def add_copy_like(name, text):
        sp = add(name, help=text)
        sp.add_argument("--window", help="selection window x1,y1,x2,y2")
        sp.add_argument("--crossing", action="store_true", help="window is crossing (else window)")
        sp.add_argument("--layer", help="select entities on this layer")
        sp.add_argument("--type", dest="etype", help="select entities of this DXF type (LINE/LWPOLYLINE/INSERT...)")
        sp.add_argument("--handle", action="append", default=[], help="add entity by handle (repeatable)")
        sp.add_argument("--all", action="store_true", help="select all entities (use with care)")
        sp.add_argument("--from", dest="base", help="base point x,y")
        sp.add_argument("--to", dest="target", help="destination point x,y")
        sp.add_argument("--delta", help="displacement dx,dy[,dz] instead of --to")
        sp.add_argument("--snap-from", help="snap base point to modes, e.g. end,mid,ins")
        sp.add_argument("--snap-to", help="snap destination point to modes, e.g. end,mid,ins")
        sp.add_argument("--tol-from", type=float, default=1.0)
        sp.add_argument("--tol-to", type=float, default=1.0)
        sp.add_argument("--timeout", type=float, default=120)
        return sp

    add_copy_like("copy", "live: COPY selected entities from base point to destination (with optional snapping)")
    add_copy_like("move", "live: MOVE selected entities from base point to destination (with optional snapping)")

    # ---- entity authoring / inspection ----
    sp_draw = add("draw", help="live: create entities (line/polyline/point/text/circle/arc/rect/insert)")
    dsub = sp_draw.add_subparsers(dest="kind", required=True)
    for nm in ("line", "rect"):
        s = dsub.add_parser(nm)
        if nm == "line":
            s.add_argument("--from", dest="src", required=True, help="start x,y[,z]")
            s.add_argument("--to", dest="dst", required=True, help="end x,y[,z]")
        else:
            s.add_argument("--corner", required=True, help="first corner x1,y1")
            s.add_argument("--other", required=True, help="opposite corner x2,y2")
        s.add_argument("--layer")
    s = dsub.add_parser("polyline")
    s.add_argument("--points", required=True, help="x,y;x,y;... (semicolon separated)")
    s.add_argument("--closed", action="store_true")
    s.add_argument("--width", type=float)
    s.add_argument("--bulge", help="comma list of bulges per vertex (optional)")
    s.add_argument("--layer")
    s = dsub.add_parser("point")
    s.add_argument("--at", required=True, help="x,y[,z]")
    s.add_argument("--layer")
    s = dsub.add_parser("text")
    s.add_argument("--at", required=True, help="insert x,y")
    s.add_argument("--text", required=True)
    s.add_argument("--height", type=float, default=2.5)
    s.add_argument("--rotation", type=float, default=0.0, help="degrees")
    s.add_argument("--style")
    s.add_argument("--halign", type=int, default=0)
    s.add_argument("--layer")
    s = dsub.add_parser("circle")
    s.add_argument("--center", required=True, help="x,y")
    s.add_argument("--radius", type=float, required=True)
    s.add_argument("--layer")
    s = dsub.add_parser("arc")
    s.add_argument("--center", required=True, help="x,y")
    s.add_argument("--radius", type=float, required=True)
    s.add_argument("--start", type=float, required=True, help="start angle in degrees")
    s.add_argument("--end", type=float, required=True, help="end angle in degrees")
    s.add_argument("--layer")
    s = dsub.add_parser("insert")
    s.add_argument("--block", required=True, help="block name already defined in the drawing")
    s.add_argument("--at", required=True, help="insertion point x,y")
    s.add_argument("--scale", type=float, default=1.0)
    s.add_argument("--rotation", type=float, default=0.0, help="degrees")
    s.add_argument("--layer")

    sp_layer = add("layer", help="live: layer list / new / set")
    lsub = sp_layer.add_subparsers(dest="kind", required=True)
    lsub.add_parser("list")
    s = lsub.add_parser("new")
    s.add_argument("name")
    s.add_argument("--color", type=int, default=7)
    s.add_argument("--linetype", default="Continuous")
    s = lsub.add_parser("set")
    s.add_argument("name")

    def add_sel(sp):
        sp.add_argument("--window", help="x1,y1,x2,y2")
        sp.add_argument("--crossing", action="store_true")
        sp.add_argument("--layer")
        sp.add_argument("--type", dest="etype")
        sp.add_argument("--handle", action="append", default=[])
        sp.add_argument("--all", action="store_true")

    sp = add("entities", help="live: list selected entities (handle/type/layer/geometry)")
    add_sel(sp)
    sp.add_argument("--limit", type=int, default=200)
    sp.add_argument("--timeout", type=float, default=60)

    sp = add("erase", help="live: erase selected entities")
    add_sel(sp)
    sp.add_argument("--timeout", type=float, default=60)

    sp_feat = add("feature", help="offline: CASS feature-code catalog from system/WORK.def")
    fsub = sp_feat.add_subparsers(dest="kind", required=True)
    s = fsub.add_parser("search")
    s.add_argument("query", nargs="?", default="")
    s.add_argument("--limit", type=int, default=50)
    s = fsub.add_parser("show")
    s.add_argument("code")
    s = fsub.add_parser("draw", help="live: insert a CASS point-symbol block with SOUTH XData")
    s.add_argument("--code", required=True)
    s.add_argument("--at", required=True, help="x,y[,z]")
    s.add_argument("--scale", type=float, default=1.0)
    s.add_argument("--rotation", type=float, default=0.0, help="degrees")
    s.add_argument("--timeout", type=float, default=60)
    s = fsub.add_parser("draw-line", help="live: create a CASS line/area feature (LWPOLYLINE + linetype + SOUTH XData)")
    s.add_argument("--code", required=True)
    s.add_argument("--points", required=True, help="x,y;x,y;... (semicolon separated)")
    s.add_argument("--closed", action="store_true")
    s.add_argument("--width", type=float, help="polyline width (default 0; XData width defaults to WORK.def width)")
    s.add_argument("--linetype", help="override linetype (default WORK.def symbol)")
    s.add_argument("--timeout", type=float, default=60)

    # one-step feature shortcuts -> feature_draw_line
    def add_feature_alias(name, text):
        sp = add(name, help=text)
        sp.add_argument("--points", required=True, help="x,y;x,y;... (semicolon separated)")
        sp.add_argument("--closed", action="store_true")
        sp.add_argument("--width", type=float, help="polyline width (default 0)")
        sp.add_argument("--linetype", help="override linetype (default WORK.def symbol)")
        sp.add_argument("--code", help="override feature code / subtype")
        sp.add_argument("--timeout", type=float, default=60)
        return sp

    sp = add_feature_alias("draw-contour", "live: contour feature shortcut (201101 首曲线/201102 计曲线/201103 间曲线)")
    sp.add_argument("--kind", choices=["first", "index", "intermediate"], default="first")
    add_feature_alias("draw-building", "live: building feature shortcut (141101 一般房屋, closed polygon)")
    add_feature_alias("draw-road", "live: road feature shortcut (164400 内部道路)")
    add_feature_alias("draw-water", "live: water feature shortcut (183101 一般单线沟渠)")
    add_feature_alias("draw-vegetation", "live: vegetation feature shortcut (214102 线状天然草地符号)")
    add_feature_alias("draw-pipe", "live: pipe feature shortcut (173340 地面下的热力管道)")

    sp_sess = add("session", help="CASS session lifecycle: start/stop/status/ensure (no user GUI steps)")
    ssub = sp_sess.add_subparsers(dest="kind", required=True)
    s = ssub.add_parser("start")
    s.add_argument("--timeout", type=float, default=150)
    s.add_argument("--mode", choices=["desktop", "isolated"], default="desktop",
                   help="desktop: current interactive desktop; isolated: dedicated hidden desktop")
    s = ssub.add_parser("stop")
    s.add_argument("--timeout", type=float, default=30)
    s.add_argument("--force", action="store_true", help="kill only the pid launched by this CLI if Quit is blocked")
    ssub.add_parser("status")
    s = ssub.add_parser("heal")
    s.add_argument("--dismiss", action="store_true", help="acknowledge safe blocking dialogs (确定/是/OK)")
    s = ssub.add_parser("ensure")
    s.add_argument("--timeout", type=float, default=150)
    s.add_argument("--mode", choices=["desktop", "isolated"], default="desktop",
                   help="desktop: current interactive desktop; isolated: dedicated hidden desktop")

    sp_c3 = add("cass3d", help="live: native CASS3D bridge (CCass3D model load / height queries, no UI clicks)")
    c3sub = sp_c3.add_subparsers(dest="kind", required=True)
    s = c3sub.add_parser("start", help="ensure CASS and attach the native CCass3D bridge")
    s.add_argument("--timeout", type=float, default=150)
    s.add_argument("--no-cass-start", action="store_true", help="reuse an already-running CASS session")
    c3sub.add_parser("status", help="show native CASS3D bridge state")
    s = c3sub.add_parser("open", help="open a CASS3D model through CCass3D::openModel")
    s.add_argument("--path", required=True, help="model path (for ContextCapture OSGB use metadata.xml)")
    s.add_argument("--wait", type=float, default=None,
                   help="seconds to wait after openModel returns (default: 20 for .xml, otherwise 0)")
    c3sub.add_parser("close-model", help="call CCass3D::closeModel")
    s = c3sub.add_parser("get-z", help="query model elevations with CCass3D::getZ")
    s.add_argument("--xy", action="append", default=None, help="x,y (repeatable; semicolon-separated allowed)")
    s.add_argument("--file", help="JSON list of [x,y] (or objects with x,y)")
    s = c3sub.add_parser("profile", help="sample a profile along an x,y polyline")
    s.add_argument("--path", required=True, help="x,y;x,y;... ordered path")
    s.add_argument("--step", type=float, default=1.0, help="sample spacing along the path in metres")
    s.add_argument("--draw", action="store_true", help="draw the valid samples as a 3D polyline")
    s.add_argument("--layer", default="CASS3D_PROFILE")
    s.add_argument("--max-points", type=int, default=200000)
    s.add_argument("--timeout", type=float, default=120)
    s = c3sub.add_parser("contour", help="sample a grid and generate contours by marching squares")
    s.add_argument("--window", required=True, help="x1,y1,x2,y2")
    s.add_argument("--interval", type=float, required=True, help="contour interval in metres")
    s.add_argument("--grid", type=float, help="grid spacing in metres (default: interval)")
    s.add_argument("--draw", action="store_true", help="draw contours (generic 3D polylines or --cass features)")
    s.add_argument("--layer", default="CASS3D_CONTOUR", help="layer for generic 3D mode")
    s.add_argument("--max-points", type=int, default=250000)
    s.add_argument("--timeout", type=float, default=180)
    s.add_argument("--cass", action="store_true", help="draw CASS feature-coded contours (201101/201102/201103)")
    s.add_argument("--index-every", type=int, default=5, help="mark every Nth basic contour as an index contour")
    s.add_argument("--intermediate", action="store_true", help="also generate half-interval intermediate contours (201103)")
    s.add_argument("--labels", action="store_true", help="create elevation TEXT labels")
    s.add_argument("--label-layer", default="ZJ")
    s.add_argument("--label-height", type=float, default=2.0)
    s = c3sub.add_parser("line3d", help="create a 3D polyline from model heights")
    s.add_argument("--path", required=True, help="x,y;x,y;...")
    s.add_argument("--step", type=float, default=0.0, help="densify spacing; 0 means vertices only")
    s.add_argument("--closed", action="store_true")
    s.add_argument("--layer", default="CASS3D_3DLINE")
    s.add_argument("--max-points", type=int, default=200000)
    s.add_argument("--timeout", type=float, default=120)
    s = c3sub.add_parser("attach", help="attach to the CCass3D object owned by a manually opened CASS3D UI model")
    s.add_argument("--index", type=int, help="0-based CASS3D UI instance index (default: 0)")
    s.add_argument("--context", help="CASS3D context pointer like 0x1234 (overrides --index)")
    s.add_argument("--vtable-rva", type=lambda x: int(x, 0), help="override the context vtable RVA for another CASS3D build")
    c3sub.add_parser("stop", help="stop the CASS3D bridge daemon (leaves CASS running)")

    sp_map = add("map", help="offline: 3D model map pipeline (rules, DOM/DSM, feature extraction)")
    map_sub = sp_map.add_subparsers(dest="kind", required=True)
    sp_map_rules = map_sub.add_parser("rules", help="validate or show semantic-to-CASS rule profiles")
    rules_sub = sp_map_rules.add_subparsers(dest="action", required=True)
    s = rules_sub.add_parser("validate", help="validate a JSON drawing rule profile")
    s.add_argument("--file", help="drawing rule profile path (default: built-in CASS 10.1 profile)")
    s.add_argument("--check-cass", action="store_true",
                   help="also verify feature codes against the local CASS WORK.def")
    s = rules_sub.add_parser("validate-extraction", help="validate an extraction-only JSON profile")
    s.add_argument("--file", required=True, help="extraction profile path")
    s = rules_sub.add_parser("show", help="print a rule profile or one semantic class")
    s.add_argument("--file", help="rule profile path (default: built-in CASS 10.1 profile)")
    s.add_argument("--class-name", dest="class_name", help="show only one semantic class")
    s = map_sub.add_parser("dom", help="render georeferenced DOM + DSM from Production_3 mesh tiles")
    s.add_argument("--model", required=True, help="Production_3 directory or its Data directory")
    s.add_argument("--out", required=True, help="output directory")
    s.add_argument("--resolution", type=float, default=0.2, help="metres per pixel (default: 0.2)")
    s.add_argument("--cols", help="tile column range, e.g. 4-9")
    s.add_argument("--rows", help="tile row range, e.g. 4-9")
    s.add_argument("--bbox", help="absolute xmin,ymin,xmax,ymax crop")
    s.add_argument("--normal-min", type=float, default=0.15,
                   help="minimum |normal.z| for upward-facing triangles (default: 0.15)")
    s.add_argument("--texture-mode", choices=["centroid", "true"], default="centroid",
                   help="fast per-triangle centroid colours or per-pixel texture warp")
    s.add_argument("--max-pixels", type=int, default=25_000_000)
    s.add_argument("--max-triangles", type=int, default=3_000_000)
    s = map_sub.add_parser("extract", help="detect semantic map features from a `map dom` output")
    s.add_argument("--dom", required=True, help="map dom output directory (with manifest.json) or its manifest")
    s.add_argument("--out", required=True, help="output feature JSON file")
    s.add_argument("--rules", help="drawing rule profile JSON (default: built-in CASS 10.1 profile)")
    s.add_argument("--extraction", help="extraction-only profile JSON (optional; otherwise use detection in --rules)")
    s.add_argument("--kinds", default="building,road,manhole",
                   help="comma-separated detector kinds: building, road, manhole")
    s.add_argument("--min-confidence", type=float, default=0.0)
    s = map_sub.add_parser("draw", help="draw feature JSON into the active CASS drawing by rule profile")
    s.add_argument("--features", required=True, help="feature JSON from `map extract`")
    s.add_argument("--rules", help="drawing rule profile JSON (default: built-in CASS 10.1 profile)")
    s.add_argument("--dry-run", action="store_true", help="plan only; do not touch CASS")
    s.add_argument("--no-labels", action="store_true", help="skip rule label templates")
    s.add_argument("--save", help="save the active CASS drawing to this DWG path after drawing")
    s.add_argument("--timeout", type=float, default=60.0, help="per-feature CASS job timeout")
    s = map_sub.add_parser("native-dsm", help="sample native CCass3D getZ on a DOM grid and publish a native DSM package")
    s.add_argument("--dom", required=True, help="existing map dom output directory (with manifest.json) or its manifest")
    s.add_argument("--out", required=True, help="output directory for the native DSM package")
    s.add_argument("--model", help="native model path for provenance (default: omit or use open model path)")

    sp = add("batch", help="run a JSON array of casscli argument arrays in one process")
    sp.add_argument("--file", required=True)

    sp_task = add("task", help="transactional task: preflight -> steps/assertions -> save -> reopen verify -> publish")
    tsub = sp_task.add_subparsers(dest="kind", required=True)
    s = tsub.add_parser("validate", help="validate a task plan without touching CASS")
    s.add_argument("--plan", required=True)
    s.add_argument("--input")
    s.add_argument("--output")
    s = tsub.add_parser("run", help="run a file-based task transaction; output is published only after verification")
    s.add_argument("--plan", required=True)
    s.add_argument("--input", help="override plan.input")
    s.add_argument("--output", help="override plan.output (must be .dwg)")
    s.add_argument("--timeout", type=float, default=90.0, help="open/save/snapshot timeout")
    s.add_argument("--session-timeout", type=float, default=150.0, help="timeout for cold-starting CASS")
    s.add_argument("--force-open", action="store_true",
                   help="discard unsaved edits in the active drawing before opening task input")
    s.add_argument("--no-restore-live", action="store_true",
                   help="skip best-effort re-open of input copy after a failed task")
    s.add_argument("--keep-work", action="store_true", help="keep staging DWG after a successful task")

    sp_panel = add("panel", help="CASS right-side feature panel: read + focus-free PostMessage clicks")
    psub = sp_panel.add_subparsers(dest="kind", required=True)
    psub.add_parser("show")
    psub.add_parser("open")
    psub.add_parser("categories")
    psub.add_parser("texts")
    psub.add_parser("windows", help="list Qt child windows under the CASS main frame (read-only)")
    s = psub.add_parser("controls", help="read UIA controls of any Qt child window by title or hwnd")
    s.add_argument("--title")
    s.add_argument("--hwnd", type=int)
    s = psub.add_parser("click-control", help="click a UIA control in any Qt child window by text")
    s.add_argument("--text", required=True)
    s.add_argument("--title")
    s.add_argument("--hwnd", type=int)
    s.add_argument("--index", type=int)
    s.add_argument("--wait", type=float, default=0.4)
    s = psub.add_parser("select-category", help="click a category on the right strip (PostMessage, focus-free)")
    s.add_argument("name")
    s = psub.add_parser("click", help="click a section header or item by visible label")
    s.add_argument("name")
    s.add_argument("--index", type=int, help="pick the Nth match when several labels match")
    s.add_argument("--wait", type=float, default=0.6)
    s = psub.add_parser("scroll", help="scroll visible panel content via focus-free WM_MOUSEWHEEL")
    s.add_argument("--delta", type=int, default=-120, help="wheel delta per step (120 = one notch)")
    s.add_argument("--steps", type=int, default=1)
    s.add_argument("--x", type=int, help="client x inside panel content area (default: 45%% width)")
    s.add_argument("--y", type=int, help="client y inside panel content area (default: 50%% height)")
    s.add_argument("--wait", type=float, default=0.2)

    sp_topo = add("topo", help="live: import survey .dat via CASS-native commands (展高程点/点号/代码/点位)")
    tsub = sp_topo.add_subparsers(dest="kind", required=True)
    s = tsub.add_parser("elevation")
    s.add_argument("--dat", required=True, help="CASS coordinate .dat (点号,编码,Y,X,H)")
    s.add_argument("--distance", type=float, help="注记高程点的距离(米); default: 全部注记")
    s.add_argument("--timeout", type=float, default=120)
    s = tsub.add_parser("label")
    s.add_argument("--dat", required=True, help="CASS coordinate .dat")
    s.add_argument("--field", choices=["number", "code", "position"], default="number")
    s.add_argument("--timeout", type=float, default=120)

    return p


def _run(args) -> dict:
    if getattr(args, "runtime", None):
        os.environ["CADCLI_RUNTIME"] = args.runtime
    if getattr(args, "cass_home", None):
        os.environ["CASS_HOME"] = args.cass_home
    if getattr(args, "oda", None):
        os.environ["ODA_FILE_CONVERTER"] = args.oda

    c = args.cmd
    if c == "doctor":
        return {"ok": True, "offline": offline.doctor(), "live": live.doctor(), "version": __version__}
    if c == "inspect":
        return offline.inspect(args.file, max_texts=args.max_texts)
    if c == "texts":
        return offline.texts(args.file, limit=args.limit)
    if c == "render":
        return offline.render(args.file, args.out, dpi=args.dpi)
    if c == "convert":
        return offline.oda_convert(args.input, args.output, fmt=args.to.upper(), version=args.version)
    if c == "hash":
        return offline.hash_file(args.file)
    if c == "live-doctor":
        return live.doctor()
    if c == "ping":
        return live.ping(timeout=args.timeout)
    if c == "status":
        return live.status(timeout=args.timeout)
    if c == "info":
        return live.info(timeout=args.timeout)
    if c == "snapshot":
        return verify.snapshot(timeout=args.timeout)
    if c == "command":
        return live.run_command(args.text, timeout=args.timeout)
    if c == "eval":
        if args.file:
            return live.eval_file(args.file, timeout=args.timeout)
        elif args.code:
            return live.run_lua(args.code, timeout=args.timeout)
        else:
            return fail("provide --file or -c/--code")
    if c == "run-script":
        return live.run_script(args.file, timeout=args.timeout)
    if c == "open":
        return live.open_drawing(args.file, timeout=args.timeout, force=getattr(args, "force", False))
    if c == "save":
        return live.save_drawing(args.dest, timeout=args.timeout, backup=not args.no_backup)
    if c == "shot":
        return live.screenshot(args.out, zoom_extents=not args.no_zoom_extents,
                               timeout=args.timeout, viewport=getattr(args, "viewport", False))
    if c == "plot":
        return live.plot_pdf(args.pdf, layout=args.layout, pc3=args.pc3, media=args.media,
                             window=args.window, scale=args.scale, origin=args.origin,
                             center=args.center, rotation=args.rotation,
                             style_sheet=args.style_sheet, preset=args.preset,
                             timeout=args.timeout)
    if c == "tfzs":
        from . import tfzs as tfzs_mod

        staff = {}
        for item in (args.staff or []):
            if "=" not in item:
                return fail("--staff expects LABEL=VALUE, e.g. 测量员=张三")
            k, v = item.split("=", 1)
            staff[k.strip()] = v
        p1 = live._parse_point(args.p1, "p1") if args.p1 else None
        p2 = live._parse_point(args.p2, "p2") if args.p2 else None
        return tfzs_mod.run_tfzs(
            mode=args.mode, title=args.title, width_dm=args.width_dm, height_dm=args.height_dm,
            east=args.east, north=args.north, scale=args.scale, rounding=args.rounding,
            delete_outside=args.delete_outside, crosshair_round=args.crosshair_round,
            strip_band=args.strip_band, staff=staff, p1=p1, p2=p2, timeout=args.timeout)
    # ---- generic GUI-to-agent layer ----
    if c == "catalog":
        if args.all:
            res = catalog.all_commands()
            if args.kind:
                res["items"] = [it for it in res["items"] if it["kind"] == args.kind]
                res["count"] = len(res["items"])
            res["items"] = res["items"][: args.limit] if args.limit else res["items"]
            return {"ok": True, **res}
        res = catalog.search(args.search, limit=args.limit, kind=args.kind)
        return {"ok": True, **res}
    if c == "menu":
        return ui.run_menu(args.name, wait=args.wait)
    if c == "prompt":
        res = ui.read_prompt()
        res["ok"] = bool(res.get("ok"))
        return res
    if c == "answer":
        info = live.post_raw(args.text)
        import time as _t

        _t.sleep(args.wait)
        return {"ok": True, "answered": args.text, "window": info}
    if c == "wait-idle":
        return ui.wait_idle(timeout=args.timeout)
    if c == "dialogs":
        return {"ok": True, "dialogs": ui.list_dialogs()}
    if c == "dialog-controls":
        try:
            d = ui.find_dialog(title=args.title, handle=args.handle, timeout=1.5)
            if not d:
                return fail("dialog not found")
            return {"ok": True, "dialog": d, "controls": ui.controls(d["handle"])}
        except CliError as e:
            return fail(str(e))
    if c == "dialog-fill":
        try:
            d = ui.find_dialog(title=args.title, handle=args.handle, timeout=1.5)
            if not d:
                return fail("dialog not found")
            fields = {}
            for item in args.field:
                if "=" not in item:
                    return fail(f"--field expects LABEL=VALUE, got {item!r}")
                k, v = item.split("=", 1)
                fields[k.strip()] = v
            checks = {}
            for item in args.check:
                if "=" not in item:
                    return fail(f"--check expects LABEL=true|false, got {item!r}")
                k, v = item.split("=", 1)
                checks[k.strip()] = v.strip().lower() in ("1", "true", "yes", "on", "选中")
            r = ui.fill_dialog(d["handle"], fields=fields, checks=checks, radios=args.radio)
            return {"ok": True, "dialog": d, **r}
        except CliError as e:
            return fail(str(e))
    if c == "dialog-click":
        try:
            d = ui.find_dialog(title=args.title, handle=args.handle, timeout=1.5)
            if not d:
                return fail("dialog not found")
            return ui.click_button(d["handle"], args.button)
        except CliError as e:
            return fail(str(e))
    if c == "dialog-cancel":
        try:
            d = ui.find_dialog(title=args.title, handle=args.handle, timeout=1.5)
            if not d:
                return fail("dialog not found")
            return ui.click_button(d["handle"], "取消")
        except CliError as e:
            return fail(str(e))
    if c == "drive":
        import json as _json

        try:
            if args.file:
                steps = _json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
            elif args.inline:
                steps = _json.loads(args.inline)
            else:
                return fail("provide --file or -e JSON")
        except Exception as e:  # noqa: BLE001
            return fail(f"cannot parse drive steps: {e}")
        return ui.drive(steps, default_timeout=args.timeout)
    if c == "snap":
        return geometry.snap(args.point, modes=args.modes, tol=args.tol, layer=args.layer,
                             timeout=args.timeout)
    if c in ("copy", "move"):
        sel = {"window": args.window, "crossing": args.crossing, "layer": args.layer,
               "type": args.etype, "handles": args.handle, "all": args.all}
        return geometry.copy_move(c, sel, base=args.base, target=args.target, delta=args.delta,
                                  snap_from=args.snap_from, snap_to=args.snap_to,
                                  tol_from=args.tol_from, tol_to=args.tol_to, timeout=args.timeout)
    if c == "draw":
        kw = vars(args).copy()
        kind = kw.pop("kind")
        if kind == "line":
            kw["from"], kw["to"] = kw.pop("src"), kw.pop("dst")
        return entities.draw(kind, **kw)
    if c == "layer":
        if args.kind == "list":
            return entities.layer_list()
        if args.kind == "new":
            return entities.layer_new(args.name, color=args.color, linetype=args.linetype)
        if args.kind == "set":
            return entities.layer_set(args.name)
    if c in ("entities", "erase"):
        sel = {"window": args.window, "crossing": args.crossing, "layer": args.layer,
               "type": args.etype, "handles": args.handle, "all": args.all}
        if c == "entities":
            return entities.entities_list(sel, limit=args.limit, timeout=args.timeout)
        return entities.erase(sel, timeout=args.timeout)
    if c == "feature":
        if args.kind == "search":
            return entities.feature_search(args.query, limit=args.limit)
        if args.kind == "show":
            return entities.feature_show(args.code)
        if args.kind == "draw":
            return entities.feature_draw(args.code, args.at, scale=args.scale,
                                         rotation=args.rotation, timeout=args.timeout)
        if args.kind == "draw-line":
            return entities.feature_draw_line(args.code, args.points, closed=args.closed,
                                              width=args.width, linetype=args.linetype,
                                              timeout=args.timeout)
    if c == "session":
        if args.kind == "start":
            return session.start(timeout=args.timeout, mode=args.mode)
        if args.kind == "stop":
            return session.stop(timeout=args.timeout, force=args.force)
        if args.kind == "ensure":
            return session.ensure(timeout=args.timeout, mode=args.mode)
        if args.kind == "heal":
            return session.heal(dismiss=args.dismiss)
        return session.status()
    if c == "cass3d":
        if args.kind == "start":
            return cass3d.start(timeout=args.timeout, start_cass=not args.no_cass_start)
        if args.kind == "status":
            return cass3d.status()
        if args.kind == "open":
            return cass3d.open_model(args.path, wait=args.wait)
        if args.kind == "attach":
            return cass3d.attach_existing(index=args.index, context=args.context,
                                          vtable_rva=args.vtable_rva)
        if args.kind == "profile":
            return cass3d.profile(args.path, step=args.step, draw=args.draw,
                                  layer=args.layer, max_points=args.max_points,
                                  timeout=args.timeout)
        if args.kind == "contour":
            return cass3d.contour(args.window, args.interval, grid=args.grid,
                                  draw=args.draw, layer=args.layer,
                                  max_points=args.max_points, timeout=args.timeout,
                                  cass=args.cass, index_every=args.index_every,
                                  intermediate=args.intermediate, labels=args.labels,
                                  label_layer=args.label_layer, label_height=args.label_height)
        if args.kind == "line3d":
            return cass3d.line3d(args.path, step=args.step, closed=args.closed,
                                 layer=args.layer, max_points=args.max_points,
                                 timeout=args.timeout)
        if args.kind == "get-z":
            try:
                pts = cass3d.parse_points(args.xy, args.file)
            except CliError as e:
                return fail(str(e))
            return cass3d.get_z(pts)
        if args.kind == "close-model":
            return cass3d.close_model()
        if args.kind == "stop":
            return cass3d.stop()
        return fail("unknown cass3d command")
    if c == "map":
        if args.kind == "dom":
            try:
                from cassmap import dom as map_dom
                return map_dom.export_dom(
                    args.model, args.out, resolution=args.resolution,
                    cols=args.cols, rows=args.rows, bbox=args.bbox,
                    normal_min=args.normal_min, texture_mode=args.texture_mode,
                    max_pixels=args.max_pixels, max_triangles=args.max_triangles,
                )
            except Exception as e:  # noqa: BLE001
                return fail(f"{type(e).__name__}: {e}")
        if args.kind == "native-dsm":
            try:
                from cassmap import native as map_native
                from . import cass3d as c3

                def _sample(points):
                    res = c3.get_z(points)
                    if not res.get("ok"):
                        raise map_native.NativeDsmError(
                            str(res.get("error") or "CASS3D getZ failed"))
                    pts = res.get("points")
                    if not isinstance(pts, list):
                        raise map_native.NativeDsmError("CASS3D getZ returned no points list")
                    return pts

                return map_native.export_native_dsm(
                    args.dom, args.out, _sample, model=args.model)
            except Exception as e:  # noqa: BLE001
                return fail(f"{type(e).__name__}: {e}")
        if args.kind == "draw":
            try:
                from cassmap import rules as map_rules
                from cassmap import write_cass
                features = write_cass.load_feature_file(args.features)
                profile = map_rules.load_profile(args.rules)
                validation = map_rules.validate_profile(profile)
                if not validation.get("ok"):
                    return fail("rule profile invalid: " + "; ".join(validation.get("errors", [])))
                plan = write_cass.plan_features(profile, features,
                                                labels=not args.no_labels)
                rules_meta = {
                    "profile": profile.get("profile"),
                    "path": str(Path(args.rules).expanduser().resolve()) if args.rules
                            else str(map_rules.builtin_profile_path()),
                }
                if args.dry_run:
                    return {"ok": True, "dry_run": True, "features": args.features,
                            "rules": rules_meta, "feature_count": plan["feature_count"],
                            "label_count": plan["label_count"], "counts": plan["counts"],
                            "draw_item_count": plan.get("draw_item_count"),
                            "hole_count": plan.get("hole_count"),
                            "plan": plan["items"]}
                from .mapdraw import CassDrawer
                result = write_cass.execute_plan(plan, CassDrawer(timeout=args.timeout))
                result["features"] = args.features
                result["rules"] = rules_meta
                if args.save:
                    save_res = live.save_drawing(args.save, timeout=max(args.timeout, 60.0),
                                                 backup=False)
                    result["save"] = save_res
                    if not save_res.get("ok"):
                        result["ok"] = False
                return result
            except Exception as e:  # noqa: BLE001
                return fail(f"{type(e).__name__}: {e}")
        if args.kind == "extract":
            try:
                from cassmap import extract as map_extract
                return map_extract.extract_map(
                    args.dom, args.out, rules_file=args.rules,
                    extraction_file=args.extraction,
                    kinds=args.kinds, min_confidence=args.min_confidence,
                )
            except Exception as e:  # noqa: BLE001
                return fail(f"{type(e).__name__}: {e}")
        if args.kind == "rules":
            from cassmap import rules as map_rules

            try:
                profile = map_rules.load_profile(args.file)
            except map_rules.RuleError as e:
                return fail(str(e))
            if args.action == "validate-extraction":
                report = map_rules.validate_extraction_profile(profile)
                if not report.get("ok"):
                    return fail("extraction profile invalid: " + "; ".join(report.get("errors", [])),
                                validation=report, profile=profile.get("profile"))
                report["profile_path"] = str(Path(args.file).expanduser().resolve())
                return report
            if args.action == "validate":
                features = None
                if args.check_cass:
                    features = entities.load_features()
                report = map_rules.validate_profile(profile, features=features)
                if not report.get("ok"):
                    return fail("rule profile invalid: " + "; ".join(report.get("errors", [])),
                                validation=report, profile=profile.get("profile"))
                report["profile_path"] = (str(Path(args.file).expanduser().resolve())
                                          if args.file else str(map_rules.builtin_profile_path()))
                report["check_cass"] = bool(args.check_cass)
                if args.check_cass:
                    report["catalog_source"] = "WORK.def"
                return report
            if args.action == "show":
                spec = profile
                if args.class_name:
                    try:
                        spec = map_rules.get_class(profile, args.class_name)
                    except map_rules.RuleError as e:
                        return fail(str(e))
                return {"ok": True, "profile": profile.get("profile"), "spec": spec}
            return fail("unknown map rules action")
        return fail("unknown map command")
    if c == "task":
        if args.kind == "validate":
            return task.validate_command(args.plan, input_override=args.input, output_override=args.output)
        return task.run_plan(
            args.plan, input_override=args.input, output_override=args.output,
            timeout=args.timeout, session_timeout=args.session_timeout,
            force_open=args.force_open, restore_live=not args.no_restore_live,
            keep_work=args.keep_work,
        )
    if c == "batch":
        import json as _json

        steps = _json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
        if not isinstance(steps, list):
            return fail("batch file must contain a JSON array of argument arrays")
        subparser = build_parser()
        results = []
        ok_all = True
        for i, st in enumerate(steps):
            allow_fail = False
            if isinstance(st, dict):
                argv = st.get("args") or st.get("argv")
                allow_fail = bool(st.get("allow_fail"))
            else:
                argv = st
            if not isinstance(argv, list) or not argv:
                results.append({"i": i, "ok": False, "error": "each step must be a non-empty argv array"})
                ok_all = False
                break
            if str(argv[0]) == "batch":
                results.append({"i": i, "ok": False, "error": "nested batch is not allowed"})
                ok_all = False
                break
            try:
                ns = subparser.parse_args([str(x) for x in argv])
                r = _run(ns)
            except SystemExit as e:
                r = fail(f"bad arguments (exit {e.code})")
            except Exception as e:  # noqa: BLE001
                r = fail(f"{type(e).__name__}: {e}")
            results.append({"i": i, "argv": argv, "ok": bool(r.get("ok")), "result": r})
            if not r.get("ok") and not allow_fail:
                ok_all = False
                break
        return {"ok": ok_all, "count": len(results), "steps": results}
    if c == "panel":
        if args.kind == "open":
            return panel.open_panel()
        if args.kind == "categories":
            res = panel.read_panel()
            if res.get("ok"):
                res["categories"] = res.pop("category_order")
            return res
        if args.kind == "texts":
            return {"ok": True, "nodes": panel.uia_nodes()}
        if args.kind == "windows":
            return panel.qt_windows()
        if args.kind == "controls":
            return panel.qt_controls(title=args.title, hwnd=args.hwnd)
        if args.kind == "click-control":
            return panel.qt_click(title=args.title, hwnd=args.hwnd, text=args.text,
                                  index=args.index, wait=args.wait)
        if args.kind == "select-category":
            return panel.select_category(args.name)
        if args.kind == "click":
            return panel.click_text(args.name, index=args.index, wait=args.wait)
        if args.kind == "scroll":
            return panel.scroll_panel(delta=args.delta, steps=args.steps,
                                      x=args.x, y=args.y, wait=args.wait)
        return panel.read_panel()
    if c == "topo":
        if args.kind == "elevation":
            return topo.import_points("elevation", args.dat, distance=args.distance,
                                      timeout=args.timeout)
        return topo.import_points(args.field, args.dat, timeout=args.timeout)
    if c in ("draw-contour", "draw-building", "draw-road", "draw-water", "draw-vegetation", "draw-pipe"):
        defaults = {
            "draw-contour": "201101", "draw-building": "141101", "draw-road": "164400",
            "draw-water": "183101", "draw-vegetation": "214102", "draw-pipe": "173340",
        }
        code = getattr(args, "code", None)
        if not code:
            if c == "draw-contour":
                code = {"first": "201101", "index": "201102", "intermediate": "201103"}[args.kind]
            else:
                code = defaults[c]
        closed = bool(getattr(args, "closed", False)) or c == "draw-building"
        return entities.feature_draw_line(code, args.points, closed=closed,
                                          width=getattr(args, "width", None),
                                          linetype=getattr(args, "linetype", None),
                                          timeout=args.timeout)
    return fail(f"unknown command: {c}")


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        # If a previous session was launched on an isolated desktop, bring this
        # CLI process onto the same desktop before touching any windows.
        from . import desktop

        desktop.activate_saved()
    except Exception:  # noqa: BLE001
        pass
    try:
        res = _run(args)
    except CliError as e:
        res = fail(str(e))
    except KeyboardInterrupt:
        res = fail("interrupted")
    except Exception as e:  # noqa: BLE001
        res = fail(f"{type(e).__name__}: {e}")
    emit(res, as_json=not args.plain)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
