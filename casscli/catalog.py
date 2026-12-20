# -*- coding: utf-8 -*-
"""CASS / AutoCAD menu command catalog built from the installed ACAD.cuix.

ACAD.cuix is a zip; MenuGroup.cui holds ~2700 <MenuMacro> entries. Each has a
<Name> (menu label, Chinese in CASS) and a <Command> macro string such as
"^C^C^Ptfzs;4;^P".  The catalog turns every menu item into something an agent
can look up and run:

  kind = simple : one command-line string (strip ^C/^P)         -> command "<s>"
  kind = semi   : tokens separated by ';' (each one Enter)       -> answer "<t>"...
  kind = diesel : AutoCAD Diesel expressions ($M=, $P, $(...))    -> needs drive/command
  kind = ctrl   : keyboard toggle (^B, ^O, ^G ...)               -> keyboard shortcut
"""
from __future__ import annotations

import os
import re
import zipfile
from pathlib import Path

from .util import CliError, cass_home


def _cuix_path() -> Path:
    p = cass_home() / "system" / "ACAD.cuix"
    if not p.is_file():
        alt = cass_home() / "system" / "acad.bak.cuix"
        if alt.is_file():
            return alt
        raise CliError(f"ACAD.cuix not found under {cass_home() / 'system'}")
    return p


def classify(raw: str) -> tuple[str, str | None, list[str]]:
    """Return (kind, normalized, tokens)."""
    s = raw.strip()
    # strip menu-echo toggles and leading cancels anywhere at the edges
    s = re.sub(r"\^P", "", s)
    s = re.sub(r"^(\^C|[\s])+", "", s)
    s = s.replace("^M", ";")  # ^M is Enter in AutoCAD menu macros
    s = s.strip()
    if not s:
        return "simple", "", []
    if "$M=" in s or "$P" in s or "$(" in s or "$(if" in s:
        return "diesel", s, []
    if re.search(r"\^[A-Za-z]", s):
        return "ctrl", s, []
    if ";" in s:
        toks = [t.strip() for t in s.split(";") if t.strip() != ""]
        return "semi", s, toks
    return "simple", s, [s]


def load_catalog() -> list[dict]:
    cuix = _cuix_path()
    try:
        z = zipfile.ZipFile(cuix)
        txt = z.read("MenuGroup.cui").decode("utf-8", "ignore")
    except Exception as e:  # noqa: BLE001
        raise CliError(f"cannot read {cuix}: {e}")
    out = []
    for b in re.findall(r"<MenuMacro\b.*?</MenuMacro>", txt, re.S):
        nm = re.search(r"<Name[^>]*>([^<]*)</Name>", b)
        cmd = re.search(r"<Command>([^<]*)</Command>", b)
        if not nm or not cmd:
            continue
        raw = cmd.group(1).strip()
        kind, norm, tokens = classify(raw)
        out.append({
            "name": nm.group(1).strip(),
            "raw": raw,
            "kind": kind,
            "command": norm,
            "tokens": tokens,
        })
    if not out:
        raise CliError("no MenuMacro entries parsed from ACAD.cuix")
    return out


def search(q: str, limit: int = 50, kind: str | None = None) -> dict:
    items = load_catalog()
    ql = q.lower()
    hits = [it for it in items if (not kind or it["kind"] == kind)
            and (ql in it["name"].lower() or ql in it["raw"].lower()
                 or ql in (it["command"] or "").lower())]
    return {"count": len(hits), "items": hits[:limit]}


def all_commands(limit: int | None = None) -> dict:
    items = load_catalog()
    return {"count": len(items), "items": items if limit is None else items[:limit]}


def resolve(name: str) -> list[dict]:
    """Exact match first, then substring match."""
    items = load_catalog()
    key = name.replace(" ", "").lower()
    exact = [it for it in items if it["name"].replace(" ", "").lower() == key]
    if exact:
        return exact
    part = [it for it in items if key in it["name"].replace(" ", "").lower()]
    return part
