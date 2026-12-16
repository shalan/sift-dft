"""``sift.json``: the design's test architecture, written by every SiFT step.

Each step writes its own copy into its attempt directory (so a resumed or
forked run keeps the right one) and records it as the output ``sift_db``; the
next step reads the nearest one up its chain (``from_ctx``).

Layout (version 1)::

    version, design, top
    ports        {se, tm, si: [...], so: [...], created: [...], used, virtual, pins, shift_clock, at_speed, mask}
    constraints  {hold: {port: 0|1}, mask_outputs: [...], clocks: [...]}
    drc          [{rule, severity, what, fix}]
    scan_cells   {replaced: n, already_scan: n, skipped: [{instance, reason}], excluded: [...]}
    chains       [{name, si, so, clock, length, cells: [instance, ...]}]   # cells from scan-in to scan-out
    atpg         {engine, patterns, inputs: [...], outputs: [...], coverage: {...}}

Also, by the step that writes them: sift_prep's ``exclude``, ``fixes``, ``flops``, ``netlist_before``, ``jtag``
(the TAP and boundary register), ``occ`` (clock control) and ``estimate`` (the pattern estimate); sift_stitch's
``stitch`` (the chain plan, the test-time choice, the JTAG hookup) and ``compress`` (the codec). The code that
writes a key is the reference for its fields.
"""
from __future__ import annotations

import json
import os

VERSION = 1


def new(design) -> dict:
    return {"version": VERSION, "design": design.name, "top": design.top,
            "ports": {}, "constraints": {}, "drc": [], "scan_cells": {}, "chains": [], "atpg": {}}


def load(path: str) -> dict:
    with open(path) as fh:
        db = json.load(fh)
    if db.get("version") != VERSION:
        raise ValueError(f"{path}: sift.json version {db.get('version')}, this SiFT reads {VERSION}")
    return db


def save(ctx, db: dict) -> str:
    path = ctx.path("sift.json")
    with open(path, "w") as fh:
        json.dump(db, fh, indent=1, sort_keys=False)
    ctx.outputs["sift_db"] = path
    return path


class NoProducer(RuntimeError):
    """No SiFT step in this ancestry. A missing recorded file is a separate error."""


def from_ctx(ctx) -> dict:
    """The nearest ``sift.json`` up the attempt's chain."""
    try:
        path = ctx.ancestor_output("sift_db")
    except KeyError:
        raise NoProducer("no sift_prep in this step's chain: list sift_prep after synth in the flow") from None
    if not os.path.isfile(path):
        raise RuntimeError(f"sift.json of an earlier step is missing: {path}")
    return load(path)
