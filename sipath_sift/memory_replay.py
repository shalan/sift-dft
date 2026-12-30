"""Drive the real TAP, sample the memory result and retain independent evidence."""
import json
import re
from pathlib import Path

from sipath.netlist import Port

from . import jtag, mbist, simcheck


def model(design, spec):
    """Select an explicitly tracked simulator input. Never substitute a zero-output model."""
    name = spec.get("model") or spec["master"] + ".v"
    files = [str(p) for p in design.rtl_data if Path(p).name == name and Path(p).is_file()]
    if len(files) != 1:
        raise ValueError(f"mbist requires exactly one {name} in rtl_data")
    return files[0]


def sequence(spec):
    bits = 36 + mbist.address_bits(spec) + 2 * spec["width"]
    cycles = mbist.cycles(spec)
    return bits, cycles, (cycles << (bits - 32)) | 2


def svf(spec, period):
    bits, cycles, expected = sequence(spec)
    return (f"! Destructive MBIST on {spec['instance']}. Park core clocks low.\n"
            f"FREQUENCY {1e9 / period:.0f} HZ;\nSTATE RESET IDLE;\nENDIR IDLE;\nENDDR IDLE;\n"
            f"SIR 4 TDI ({int(mbist.IR, 2):X});\nSDR {bits} TDI (A5);\n"
            f"SDR {bits} TDI (0) TDO (1) MASK (1);\nRUNTEST {cycles} TCK;\n"
            f"SDR {bits} TDI (0) TDO ({expected:X}) MASK ({(1<<bits)-1:X});\nSIR 4 TDI (F);\n")


def testbench(top, tap, period):
    ports = [Port(**p) for p in tap["ports"]]
    (tck, tms, tdi, tdo, reset), decl, names, bound, init = jtag._tb_pins(tap["pins"], ports)
    bits, cycles, _ = sequence(tap["mbist"])
    lines = [chr(96) + "timescale 1ns/1ps", "module sift_mbist_tb;"]
    for p in ports:
        kind = "reg" if p.direction == "input" else "wire"
        lines.append(f"  {kind} {jtag._decl(p)};")
    lines.extend(decl)
    connections = ", ".join(f".{jtag._ident(n)}({jtag._ident(n)})" for n in names)
    lines.append(f"  {jtag._ident(top)} dut ({connections});")
    half = period / 2
    lines.append(f"""
  reg [{bits-1}:0] reply;
  reg sample;
  task tick(input m, input d);
    begin
      {tms}=m; {tdi}=d; #{half:g} sample={tdo}; {tck}=1; #{half:g} {tck}=0;
    end
  endtask
  task sir(input [3:0] op);
    integer i;
    begin
      tick(1,0); tick(1,0); tick(0,0); tick(0,0);
      for(i=0;i<4;i=i+1) tick(i==3,op[i]);
      tick(1,0); tick(0,0);
    end
  endtask
  task sdr(input [{bits-1}:0] cmd);
    integer i;
    begin
      tick(1,0); tick(0,0); tick(0,0);
      for(i=0;i<{bits};i=i+1) begin
        tick(i=={bits-1},cmd[i]); reply[i]=sample;
      end
      tick(1,0); tick(0,0);
    end
  endtask
  initial begin""")
    for p in ports:
        if p.direction == "input":
            lines.append(f"    {jtag._ident(p.name)} = 0;")
    for pin, value in init:
        lines.append(f"    {pin} = {value};")
    lines.append(f"""    #{period:g} {reset}=0; #{period:g} {reset}=1; #{period:g};
    repeat(6) tick(1,0); tick(0,0);
    sir(4'b{mbist.IR}); sdr(8'ha5); sdr(0);
    $display("SIFT_MBIST_BUSY %b",reply[0]);
    repeat({cycles}) tick(0,0);
    sdr(0); $display("SIFT_MBIST_RESULT %b",reply);
    sir(4'hf); $finish;
  end
endmodule""")
    return "\n".join(lines) + "\n"


def decode(spec, log):
    bits, cycles, expected = sequence(spec)
    result = {"instance": spec["instance"], "pass": False, "expected_cycles": cycles}
    diagnostic = simcheck.first_diagnostic(log)
    if diagnostic:
        return dict(result, reason=diagnostic, first_diagnostic=diagnostic)
    replies = re.findall(r"^SIFT_MBIST_RESULT ([01xz]+)$", log, re.M)
    if len(replies) != 1 or len(replies[0]) != bits or not set(replies[0]) <= {"0", "1"}:
        return dict(result, reason="missing, ambiguous or unknown MBIST result", raw=replies[:2])
    raw = int(replies[0], 2)
    result.update(cycles=raw >> (bits-32), busy=bool(raw & 1), done=bool(raw & 2),
                  failed=bool(raw & 4), aborted=bool(raw & 8))
    if result["failed"]:
        a, w = mbist.address_bits(spec), spec["width"]
        result["first_failure"] = {"address": (raw >> 4) & ((1 << a) - 1),
                                   "expected": (raw >> (4+a)) & ((1 << w) - 1),
                                   "observed": (raw >> (4+a+w)) & ((1 << w) - 1)}
    if re.findall(r"^SIFT_MBIST_BUSY (.*)$", log, re.M) != ["1"]:
        return dict(result, reason="start was not acknowledged")
    if result["busy"]:
        return dict(result, reason="completion timeout")
    if raw != expected:
        return dict(result, reason="memory mismatch" if result["failed"] else "invalid completion or cycle count")
    result["pass"] = True
    return result


def replay(ctx, tap, net, models, period, inventory):
    spec = tap["mbist"]
    tb, sim, log, vectors, path = [ctx.path("sift_mbist" + suffix)
                                   for suffix in ("_tb.v", ".vvp", ".log", ".svf", ".json")]
    Path(tb).write_text(testbench(ctx.design.top, tap, period))
    Path(vectors).write_text(svf(spec, period))
    try:
        simcheck.run_checked(ctx, ["iverilog", "-g2012", "-DFUNCTIONAL", "-DUNIT_DELAY=#1", "-s", "sift_mbist_tb",
                                   "-o", sim, tb, net, *models], ctx.path("sift_mbist_compile.log"))
        data = decode(spec, simcheck.run_checked(ctx, ["vvp", "-n", sim], log))
    except simcheck.SimulationError as error:
        data = {"instance": spec["instance"], "pass": False, "reason": str(error), "first_diagnostic": str(error)}
    except RuntimeError as error:
        data = {"instance": spec["instance"], "pass": False, "reason": str(error)[:400]}
    data["untested"] = {n: "outside the selected binding" for n in sorted(set(inventory) - {spec["instance"]})}
    Path(path).write_text(json.dumps(data, indent=2) + "\n")
    ctx.outputs.update(sift_mbist=path, sift_mbist_svf=vectors)
    ctx.metrics["sift_mbist_pass"] = data["pass"]
    if "cycles" in data:
        ctx.metrics["sift_mbist_cycles"] = data["cycles"]
    return dict(data, evidence=[path, vectors, tb, log])


def summary(data):
    if not data:
        return "missing required memory test"
    detail = f"{data['instance']}, {data.get('cycles', '?')} cycles"
    if data.get("reason"):
        detail += f", {data['reason']}"
    if data.get("first_failure"):
        f = data["first_failure"]
        detail += f", word {f['address']} expected {f['expected']:#x}, observed {f['observed']:#x}"
    return detail
