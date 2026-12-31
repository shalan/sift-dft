"""Post-integration OpenSTA checks at the external GPIOs of the JTAG starter."""
from __future__ import annotations

import math
import re
from pathlib import Path

from sipath import registry
from sipath.params import Param
from sipath.tools.run import run_tool

from . import chip, simcheck
from .testsdc import sta_name

PAD = "padframe/area1_gpio_pad"
MUX = "user_project/sift_jtag_scan_clkmux_0"
# Active-low OE_N transition, followed by the equivalent output transition in OpenSTA.
TDO_ARCS = {"enable_Z1": ("fall", "rise"), "enable_Z0": ("fall", "fall"),
            "release_0Z": ("rise", "rise"), "release_1Z": ("rise", "fall")}
EDGE = {"rise": "^", "fall": "v"}
MODES = ("tap", "shift", "capture")
SOURCES = ("frame_top", "frame_io", "model:constant_block", "model:xres_buf", "model:user_id_programming",
           "powered_wrapper")
# The unused output direction of the externally driven pads is unconstrained.
# Ignore only top-level non-test ports in the RC inventory. All internal
# unannotated drivers or partial annotations make the result inconclusive.
# The pad libraries of sky130 have a zero default fanout load. It counts for fanout limits only, not for delays.
FANOUT = re.compile(r"^Warning 1171: .* default_fanout_load is 0\.0\.\n", re.M)
SUPPLY = re.compile(r"(?:v(?:dd|ss)(?:io|a|d)(?:[12])?(?:_2)?|resetb)$")


def quote(path):
    if re.search(r"[{}\\\r\n]", path):
        raise ValueError(f"unsupported timing path {path!r}")
    return "{" + path + "}"


def scenarios(release, period, cells, mode):
    """Constrain the actual top. Keep gate, mux and scan enable dynamic for TAP checks."""
    if (mode not in MODES or not cells or len(set(cells)) != len(cells)
            or any(not re.fullmatch(r"[a-zA-Z0-9_.$\[\]]+", c) for c in cells)):
        raise ValueError("invalid chip timing endpoints or mode")
    from .chip_views import constraints
    io = constraints(release["io"])
    sdc = ["set_units -time ns -capacitance pF",
           f"create_clock -name external_tck -period {period} [get_ports {{gpio[9]}}]",
           "set_propagated_clock [get_clocks external_tck]",
           f"set_clock_uncertainty {io['uncertainty_ns']} [get_clocks external_tck]",
           f"set_input_transition {io['input_transition_ns']} [get_ports {{gpio[9] gpio[10] gpio[11]}}]",
           f"set_load {io['load_pf']} [get_ports {{gpio[13]}}]",
           "set_case_analysis 1 [get_ports {gpio[12] resetb}]",
           "set_case_analysis 0 [get_ports {gpio[0]}]"]
    for kind in ("min", "max"):
        sdc += [f"set_input_delay -clock external_tck -{kind} {io['input_'+kind+'_ns']} "
                "[get_ports {gpio[10] gpio[11]}]",
                f"set_output_delay -clock external_tck -{kind} {io['output_'+kind+'_ns']} "
                "[get_ports {gpio[13]}]"]
    paths = {"worst": ""}
    if mode == "tap":
        paths.update(tdi="-from [get_ports {gpio[11]}]", tms="-from [get_ports {gpio[10]}]")
        for polarity in ("rise", "fall"):
            paths["tdo_" + polarity] = (f"-through [get_pins {{{PAD}[13]/OUT}}] "
                                        f"-{polarity}_to [get_ports {{gpio[13]}}]")
        for key, (control, output) in TDO_ARCS.items():
            paths[key] = (f"-{control}_through [get_pins {{{PAD}[13]/OE_N}}] "
                          f"-{output}_to [get_ports {{gpio[13]}}]")
    else:
        sdc += [f"set_case_analysis 1 [get_pins {{{MUX}/S}}]",
                f"set_case_analysis 1 [get_pins {{{release['gate_enable']}}}]"]
        shift = int(mode == "shift")
        for i, cell in enumerate(cells):
            stem = "user_project/" + sta_name(cell)
            sdc.append(f"set_case_analysis {shift} [get_pins {{{stem}/SCE}}]")
            paths[f"scan{i}"] = f"-to [get_pins {{{stem}/{'SCD' if shift else 'D'}}}]"
    return "\n".join(sdc) + "\n", paths


def script(sources, libraries, spef, sdc, paths):
    """Read the very same frame hierarchy and the corresponding logical wrapper."""
    lines = [f"read_liberty {quote(lib)}" for lib in libraries]
    lines += [f"read_verilog {quote(path)}" for path in sources]
    lines += ["link_design -no_black_boxes caravel_openframe",
              f"read_spef {quote(spef)}", f"read_sdc {quote(sdc)}", "report_units"]
    if "tdo_rise" in paths:
        lines += ["puts SIFT_OE_EDGES",
                  f"report_edges -from [get_pins {{{PAD}[13]/OE_N}}] -to [get_pins {{{PAD}[13]/PAD}}]"]
    lines += ["puts SIFT_ANNOTATION", "report_parasitic_annotation -report_unannotated",
              "puts SIFT_CHECKS",
              "check_setup -verbose -unconstrained_endpoints -no_clock -multiple_clock -loops -generated_clocks",
              "puts SIFT_CLOCKS",
              "foreach p [all_registers -clock external_tck -clock_pins] {puts [get_full_name $p]}"]
    for check, kind in (("setup", "max"), ("hold", "min")):
        for name, flags in paths.items():
            lines += [f"puts SIFT_PATH_{check}_{name}",
                      f"report_checks -path_delay {kind} {flags} -sort_by_slack -format full_clock_expanded "
                      "-fields {input_pin} -digits 8 -no_line_splits"]
    return "\n".join([*lines, "puts SIFT_DONE", ""])


def _external(name, protected):
    match = re.fullmatch(r"gpio\[(\d+)\]", name)
    return bool(SUPPLY.fullmatch(name) or (match and int(match[1]) < 44 and int(match[1]) not in protected))


def inventory(text):
    """Check the actual reported exception lists, including the number of names."""
    annotation, checks = text.split("SIFT_CHECKS\n")
    ignored = []
    matches = list(re.finditer(r"^Found (\d+) (partially )?unannotated drivers?\.\s*$", annotation, re.M))
    if len(matches) != 2 or matches[0][2] or not matches[1][2] or int(matches[1][1]):
        raise ValueError("missing or partial parasitic annotation")
    unannotated = annotation[matches[0].end():matches[1].start()].split()
    if (len(unannotated) != int(matches[0][1])
            or any(not _external(p, {9, 10, 11, 13}) for p in unannotated)):
        raise ValueError(f"unannotated test or internal drivers {unannotated[:12]}")
    if checks.strip():
        warning = re.fullmatch(r"Warning: There (?:are|is) (\d+) unconstrained endpoints?\.\n(.*)",
                               checks.strip(), re.S)
        if not warning:
            raise ValueError(f"clock or constraint check failed {checks[:400]}")
        ignored = warning[2].split()
        if len(ignored) != int(warning[1]) or any(not _external(p, {13}) for p in ignored):
            raise ValueError(f"unconstrained chip endpoints {ignored[:12]}")
    return {"outside_scope_unconstrained": ignored, "outside_scope_unannotated": unannotated}


def _oe_edges(header):
    """Require the linked pad to expose both three-state roles with active-low control.

    OpenSTA writes "PAD driver" for a bidirectional pin, a condition for each arc with a ``when``, and marks the
    arcs of the drive modes that the pad's constant pins rule out. Those are no evidence."""
    if header.splitlines().count("SIFT_OE_EDGES") != 1:
        raise ValueError("missing TDO three-state timing inventory")
    role, found = None, set()
    for line in header.split("SIFT_OE_EDGES\n")[1].splitlines():
        group = re.fullmatch(r"OE_N -> PAD (?:driver )?tristate (enable|disable)", line.strip())
        if group:
            role = "enable" if group[1] == "enable" else "release"
            continue
        if role and line.strip() == "Disabled by constant":
            role = "disabled"
        if role == "disabled" or (role and line.strip().startswith("Condition: ")):
            continue
        arc = re.fullmatch(r"\s*([\^v]) -> (Z[01]|[01]Z)\s+(\S+):(\S+)\s*", line)
        if not role or not arc or not all(math.isfinite(float(v)) for v in arc.groups()[2:]):
            raise ValueError(f"unrecognized TDO timing arc: {line}")
        key = role + "_" + arc[2]
        if key not in TDO_ARCS or arc[1] != EDGE[TDO_ARCS[key][0]]:
            raise ValueError(f"incorrect TDO {role} transition: {line}")
        found.add(key)
    missing = TDO_ARCS.keys() - found
    if missing:
        raise ValueError(f"missing TDO three-state arcs: {sorted(missing)}")
    return sorted(found)


def grade(log, paths, cells, gate):
    log = FANOUT.sub("", log)
    if (log.splitlines().count("SIFT_DONE") != 1 or "SIFT_ANNOTATION\n" not in log
            or "SIFT_CLOCKS\n" not in log or "SIFT_CHECKS\n" not in log
            or not re.search(r"^\s*time 1ns$", log, re.M) or not re.search(r"^\s*capacitance 1pF$", log, re.M)):
        raise ValueError("incomplete OpenSTA output or incorrect units")
    header, rest = log.split("SIFT_ANNOTATION\n", 1)
    if (re.search(r"^(?:Warning|Error)(?: \d+)?:", header, re.M | re.I)
            or re.search(r"^(?:Error(?: \d+)?|Warning \d+):", log, re.M | re.I)):
        raise ValueError(f"OpenSTA diagnostics require review {header[-450:]}")
    checks, rows = rest.split("SIFT_CLOCKS\n", 1)
    result = inventory(checks)
    if "tdo_rise" in paths:
        result["tdo_arcs"] = _oe_edges(header)
    clocks = rows.split("SIFT_PATH_", 1)[0].split()
    if (not any(p.startswith("user_project/sift_jtag_") for p in clocks)
            or not all(f"user_project/{cell}/CLK" in clocks for cell in cells)):
        raise ValueError("missing propagated TAP or scan register clocks")
    result["clock_pins"] = clocks
    reports = re.findall(r"^SIFT_PATH_(setup|hold)_(\w+)\n(.*?)(?=^SIFT_(?:PATH_|DONE))", rows, re.M | re.S)
    required = {(kind, name) for kind in ("setup", "hold") for name in paths}
    if len(required) != len(reports) or {(k, n) for k, n, _ in reports} != required:
        raise ValueError("incomplete setup or hold path coverage")
    failures = []
    for check, name, report in reports:
        slacks = re.findall(r"^\s*([-+]?\d+(?:\.\d+)?)\s+slack \((MET|VIOLATED)\)", report, re.M)
        if not slacks or "No paths found" in report or "Warning:" in report:
            raise ValueError(f"no constrained {check} path for {name}")
        result.setdefault(check, {})[name] = min(float(v) for v, _ in slacks)
        if any(status == "VIOLATED" or float(v) < 0 for v, status in slacks):
            failures.append(f"{name} {check}")
        if name == "worst":
            continue
        required_pins = ["gpio[9] (", PAD + "[9]/IN ", "clock external_tck"]
        if name in ("tms", "tdi"):
            pad = 10 if name == "tms" else 11
            required_pins += [f"{PAD}[{pad}]/IN ", f"Startpoint: gpio[{pad}] ", "Endpoint: user_project/sift_jtag_"]
        elif name.startswith("tdo_") or name in TDO_ARCS:
            if name in TDO_ARCS:
                control, output = TDO_ARCS[name]
                required_pins.append(f"{EDGE[control]} {PAD}[13]/OE_N ")
            else:
                output = name.split("_")[1]
                required_pins.append(f"{PAD}[13]/OUT ")
            required_pins += ["Endpoint: gpio[13] ", f"{EDGE[output]} {PAD}[13]/PAD ",
                              f"{EDGE[output]} gpio[13] (", "Path Type: " + ("max" if check == "setup" else "min")]
        else:
            instance = "user_project/" + cells[int(name[4:])]
            required_pins += [f"Endpoint: {instance} ", f"{instance}/CLK ", MUX + "/X ",
                              gate.rsplit("/", 1)[0] + "/X "]
        missing = [pin for pin in required_pins if pin not in report]
        if missing:
            raise ValueError(f"wrong {check} path for {name}, missing {missing}")
    if "tdo_arcs" in result:
        for check in ("setup", "hold"):
            slacks = result[check]
            for role in ("tdo", "enable", "release"):
                slacks[role] = min(v for name, v in slacks.items() if name.startswith(role + "_"))
    result.update(status="failed" if failures else "passed", violations=failures)
    return result


def analyze(ctx, data, views, cells, period, evidence, results):
    sources = [data["files"][k]["path"] for k in SOURCES]
    release = views["release"]
    for corner, view in views["corners"].items():
        libraries = [data["wrapper_corners"][corner]["liberty"]["path"]]
        libraries += [lib["path"] for lib in view["frame_liberty"]]
        spef = view["spef"]["path"]
        results[corner] = {}
        for mode in MODES:
            prefix = f"{corner}_{mode}"
            sdc, tcl, log = (ctx.path(prefix + suffix) for suffix in (".sdc", ".tcl", ".log"))
            constraints, paths = scenarios(release, period, cells, mode)
            Path(sdc).write_text(constraints)
            Path(tcl).write_text(script(sources, libraries, spef, sdc, paths))
            evidence.extend([sdc, tcl])
            try:
                output = run_tool(ctx, ["sta", "-no_init", "-exit", tcl], log,
                                  mounts=[*sources, *libraries, spef])
                result = grade(output, paths, cells, release["gate_enable"])
            except (RuntimeError, ValueError) as exc:
                result = {"status": "inconclusive", "reason": str(exc)[:700]}
            if Path(log).is_file():
                evidence.append(log)
            else:
                result = {"status": "inconclusive", "reason": "missing OpenSTA log"}
            results[corner][mode] = dict(result, sdc=sdc, log=log)


def summary(results):
    runs = [(f"{c}/{m}", r) for c, modes in results.items() for m, r in modes.items()]
    failed = [key for key, r in runs if r["status"] == "failed"]
    missing = [key for key, r in runs if r["status"] == "inconclusive"]
    if not runs or any(set(modes) != set(MODES) for modes in results.values()):
        return {"status": "inconclusive", "detail": "missing timing modes or corners"}
    if failed or missing:
        return {"status": "failed" if failed else "inconclusive",
                "detail": f"Timing violations in {failed}, incomplete evidence in {missing}"}
    worst = {k: min(min(r[k].values()) for _, r in runs) for k in ("setup", "hold")}
    return {"status": "passed", "worst_ns": worst,
            "detail": f"External TCK at {len(results)} corners, worst setup {worst['setup']:g} ns "
                      f"and hold {worst['hold']:g} ns"}


@registry.step("sift_chip_timing", tool=True, score="sift_done", requires={"sift_chip_replayed"}, params=[
    Param("views", "str", None, "absolute path to the chip timing index produced by sipath_sift.chip_views"),
    Param("digest", "str", None, "SiPath file digest of the expected index")])
def sift_chip_timing(ctx):
    """Qualify external TCK at every assembly corner after successful functional chip replay."""
    evidence = []
    result = {"scope": "external TCK", "corners": {}, "false_paths": [], "multicycle_paths": [],
              "case_analysis": {"all": "TRST_N and resetb high, functional clock low",
                                "tap": "dynamic scan controls", "shift": "gate and mux enabled, SCE high",
                                "capture": "gate and mux enabled, SCE low"}}
    try:
        from sipath.assembly import current
        from . import chip_views
        data = current(ctx)
        node, functional = chip.producer(ctx, "sift_chip_replay")
        if (functional["status"] != "passed" or functional.get("first_diagnostic")
                or data["identity"] != functional["assembly"]):
            raise ValueError("need passing pad replay of this assembly")
        # Even an intact result from an older grader can contain a simulator error.
        for name in ("compile.log", "replay.log"):
            path = Path(node.dir).absolute() / name
            if not node.artifacts.get(str(path)):
                raise ValueError(f"missing recorded pad replay evidence: {name}")
            diagnostic = simcheck.first_diagnostic(path.read_text(errors="replace"))
            if diagnostic:
                raise ValueError(f"pad replay diagnostic: {diagnostic}")
        result["wrapper_qualification"] = data["wrapper_qualification"]
        if data["wrapper_qualification"]["status"] != "qualified":
            raise ValueError("wrapper signoff incomplete, functional assembly evidence only")
        _, db = chip.producer(ctx, "sift_db")
        chip.validate(data, db)
        cells = db["chains"][0]["cells"]
        if len(cells) != 8:
            raise ValueError("missing SCAN endpoints")
        result.update(assembly=data["identity"], tck_period_ns=functional["tck_period_ns"], scan_cells=cells)
        path = ctx.params.get("views")
        if not path or not Path(path).is_absolute():
            raise ValueError("a chip timing index with full-chip SPEF and matching frame libraries is required")
        views = chip_views.load(data, path, ctx.params.get("digest"), evidence)
        result.update(index=path, digest=ctx.params["digest"], tester=views["release"])
        analyze(ctx, data, views, cells, functional["tck_period_ns"], evidence, result["corners"])
        result.update(summary(result["corners"]))
    except (ImportError, KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
        result.update(status="inconclusive", detail=f"chip timing incomplete: {exc}")
    ctx.metrics.update(sift_chip_timing_pass=result["status"] == "passed")
    chip.record(ctx, "sift_chip_timing", result, evidence)
