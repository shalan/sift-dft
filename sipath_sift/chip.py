"""Functional replay at the external GPIOs of the integrated OpenFrame starter."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from sipath import registry
from sipath.fingerprint import file_hash

from . import config, simcheck

# The tester contract is fixed independently of the wrapper generator and stitch database.
PINS = dict(tck="gpio_in[9]", tms="gpio_in[10]", tdi="gpio_in[11]", trst_n="gpio_in[12]",
            tdo="gpio_out[13]", tdo_oeb="gpio_oeb[13]")
CELLS = [f"gpio_in[{i}]" for i in range(1, 5)] + [f"gpio_out[{i}]" for i in range(5, 9)]
RESULT = re.compile(r"^CHIP_RESULT patterns=(\d+) bits=(\d+) clocks=(\d+)$", re.M)
FAIL = re.compile(r"^CHIP_FAIL check=(\S+) vector=(-?\d+) bit=(-?\d+) completed=(\d+) clocks=(\d+) gpio=(\S+)$", re.M)


def validate(data, db):
    if data["top"] != "caravel_openframe" or data["wrapper"] != "openframe_project_wrapper":
        raise ValueError("expected an assembled OpenFrame starter")
    for i in range(14):
        if data["pads"].get(f"gpio[{i}]") != {"input": f"gpio_in[{i}]", "output": f"gpio_out[{i}]",
                                               "enable_low": f"gpio_oeb[{i}]"}:
            raise ValueError(f"incorrect assembly map at gpio[{i}]")
    tap = db["jtag"]
    if (tap["pins"] != PINS or tap["idcode"] != 1 or [c["bit"] for c in tap["cells"]] != CELLS
            or [c["length"] for c in db["chains"]] != [8] or not db["ports"].get("virtual")
            or db.get("occ") or db.get("compress")):
        raise ValueError("chip replay requires the uncompressed 4x4 JTAG starter, one chain, IDCODE 1")


def vectors(svf, count, period):
    """Accept exactly SiFT's stuck-at SVF dialect, including its final unload."""
    if not count or not math.isfinite(period) or period < 10:
        raise ValueError("empty pattern set or invalid TCK period")
    lines = [line.strip() for line in svf.splitlines() if line.strip() and not line.startswith("!")]
    header = [f"FREQUENCY {1e9 / period:.13g} HZ;", "TRST ON;", "TRST OFF;", "ENDIR IDLE;", "ENDDR IDLE;",
              "STATE RESET;", "STATE IDLE;", "SIR 4 TDI (4);"]
    if (lines[:len(header)] != header or lines[-1] != "STATE RESET;"
            or len(lines) != len(header) + count + 2):
        raise ValueError("unexpected SVF commands or vector count")
    shifts = []
    for i, line in enumerate(lines[len(header):-1]):
        word = r"\(([0-9a-fA-F]{4})\)"
        m = re.fullmatch("SDR 16 TDI " + word + (" TDO " + word + " MASK " + word if i else "") + ";", line)
        if not m:
            raise ValueError(f"invalid SVF shift {i}")
        data, want, mask = (int(s, 16) for s in (m.groups() if i else (*m.groups(), "0", "0")))
        if (i and not mask) or (i == count and data):
            raise ValueError(f"unobserved response or invalid final unload at shift {i}")
        shifts.append((data, want, mask))
    return shifts


def testbench(shifts, period):
    lines = [f"    vector_id = {i - 1}; shift(0,16,16'h{ti:04x},16'h{to:04x},16'h{mask:04x});"
             for i, (ti, to, mask) in enumerate(shifts)]
    tb = Path(__file__).with_name("templates").joinpath("openframe_sift", "chip_tb.v.in").read_text()
    return tb.replace("@HALF@", f"{period / 2:g}").replace("@VECTORS@", "\n".join(lines))


def _diagnostic(line, shifts):
    return dict(status="failed", detail=line, first_diagnostic=line, of=len(shifts) - 1, replayed=0)


def grade(log, shifts):
    total = len(shifts) - 1
    diagnostic = simcheck.first_diagnostic(log)
    if diagnostic:
        return _diagnostic(diagnostic, shifts)
    failure = FAIL.search(log)
    if failure:
        check, vector, bit, done, clocks, gpio = failure.groups()
        return dict(status="failed", detail=f"{check} at vector {vector}, bit {bit}", of=total,
                    first_failure=dict(check=check, vector=int(vector), bit=int(bit), gpio=gpio),
                    replayed=int(done), clocks=int(clocks))
    results = RESULT.findall(log)
    if len(results) != 1 or "CHIP_FAIL" in log:
        raise ValueError("missing or ambiguous chip simulation result")
    done, bits, clocks = map(int, results[0])
    if (done != total or not total or bits != sum(mask.bit_count() for _, _, mask in shifts)
            or not bits or clocks != 181 + 21 * len(shifts)):
        raise ValueError("incomplete chip replay or missing comparisons")
    return dict(status="passed", replayed=done, of=total, compared_bits=bits, clocks=clocks,
                detail=f"{done} of {total} vectors, {bits} bits compared at gpio[13], functional only")


def producer(ctx, key):
    """Reject changed or unrecorded vector sources, including their referenced SVF."""
    from sipath.scheduler import artifacts_changed
    node = ctx.parent
    while node is not None and key not in node.outputs:
        node = node.parent
    if node is None:
        raise ValueError(f"missing preceding {key}")
    path = node.outputs[key]
    if (not node.artifacts or not file_hash(path) or node.artifacts.get(path) != file_hash(path)
            or artifacts_changed(node)):
        raise ValueError(f"missing or changed {key} evidence")
    return node, json.loads(Path(path).read_text())


def simulate(ctx, data, shifts, period, evidence):
    files = data["files"]
    models = [f["path"] for k, f in files.items() if k.startswith("model:")]
    sources = [files[k]["path"] for k in ("frame_top", "frame_io", "powered_wrapper")] + models
    tb, exe = ctx.path("chip_tb.v"), ctx.path("chip.vvp")
    compile_log, log = ctx.path("compile.log"), ctx.path("replay.log")
    Path(tb).write_text(testbench(shifts, period))
    evidence.append(tb)
    try:
        evidence.append(compile_log)
        simcheck.run_checked(ctx, ["iverilog", "-g2012", "-DFUNCTIONAL", "-DUNIT_DELAY=#1", "-DUSE_POWER_PINS",
                                   "-s", "chip_tb", "-o", exe, tb, *sources], compile_log, mounts=sources)
        evidence.append(log)
        output = simcheck.run_checked(ctx, ["vvp", exe], log)
    except simcheck.SimulationError as exc:
        return _diagnostic(str(exc), shifts)
    return grade(output, shifts)


def record(ctx, name, result, evidence):
    path = ctx.path(name + ".json")
    Path(path).write_text(json.dumps(result, indent=2) + "\n")
    check = dict(status=result["status"], required=True, detail=result["detail"], evidence=[path, *evidence])
    ctx.outputs.update(checkpoint=path, check_only=True, checks={name: check}, reports={name: path})
    ctx.outputs[name] = path


@registry.step("sift_chip_replay", tool=True, score="sift_done", requires={"chip_gds", "test_patterns"},
               provides={"sift_chip_replayed"})
def sift_chip_replay(ctx):
    """Exercise the assembled OpenFrame 4x4 starter via its external pads after integrate with assembly_views."""
    evidence = []
    result = {"scope": "external pads", "timing": "not evaluated", "replayed": 0}
    try:
        from sipath.assembly import current
        data = current(ctx)
        result.update(assembly=data["identity"], assumptions=data["assumptions"],
                      wrapper_qualification=data["wrapper_qualification"])
        _, db = producer(ctx, "sift_db")
        validate(data, db)
        node, replay = producer(ctx, "sift_replay")
        _, patterns = producer(ctx, "patterns")
        scan = replay["jtag_scan"]
        svf = scan["svf"]
        count = len(patterns["patterns"])
        if (not node.artifacts.get(svf) or node.artifacts[svf] != file_hash(svf) or scan["of"] != count
                or not scan["replayed"] or scan["failed"] or scan["length"] != 16):
            raise ValueError("missing, failed or inconsistent wrapper JTAG replay")
        evidence.append(svf)
        period = float(config.settings(ctx.design)["tap"]["tck_period"])
        shifts = vectors(Path(svf).read_text(), count, period)
        result.update(of=count, svf=file_hash(svf), tck_period_ns=period)
        result.update(simulate(ctx, data, shifts, period, evidence))
    except (ImportError, OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
        result.update(status="inconclusive", detail=f"chip replay incomplete: {exc}")
    ctx.metrics.update(sift_chip_replayed=result["replayed"], sift_chip_replay_pass=result["status"] == "passed")
    record(ctx, "sift_chip_replay", result, evidence)
