"""Map a small SRAM test wrapper on SKY130 HD and exercise the actual TAP."""
import argparse
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import yaml
from sipath.netlist import parse_verilog
from sipath.tools.openroad.session import NativeRunner

from sipath_sift import edit, equiv, jtag, libmodel, mbist, memory_replay

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--sky130", type=Path, default=Path.home() / ".ciel/sky130A")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    hd = args.sky130.resolve() / "libs.ref/sky130_fd_sc_hd"
    std = hd / "lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
    lib = libmodel.load(str(std), str(HERE / "demo_ram.lib"))
    spec = yaml.safe_load((HERE / "mbist.yaml").read_text())["extensions"]["sift"]["mbist"]
    mod = parse_verilog((HERE / "bank.v").read_text(), "bank")
    ports = list(mod.ports)
    cells = jtag.plan(ports, {"clk"})
    pins = {key: key for key in jtag.TEST_HOLDS} | {"tdo": "tdo"}
    memory = mbist.bind(mod, lib, spec, ["clk"])
    files = {k: str(out / (k + ".v")) for k in ("stub", "wrapper", "rtl", "out")}
    Path(files["stub"]).write_text(jtag.stub("bank_core", mod.ports))
    scan = dict(clocks=["clk"], buffer=("sky130_fd_sc_hd__buf_1", "A", "X"),
                mux=("sky130_fd_sc_hd__mux2_1", "A0", "A1", "S", "X"))
    Path(files["wrapper"]).write_text(jtag.wrapper("bank", "bank_core", ports, cells, pins, 1, scan, memory))
    Path(files["rtl"]).write_text("\n".join(p.read_text() for p in sorted(mbist.RTL.glob("*.v"))))
    script = out / "map.ys"
    script.write_text(jtag.synth_script("bank", std, [], None, None, files))
    subprocess.run(["yosys", "-q", script], check=True)
    merged = jtag.merge(mod, parse_verilog(Path(files["out"]).read_text(), "bank"))
    net = out / "bank_mapped.v"
    net.write_text(edit.write(merged))
    ctx = SimpleNamespace(dir=str(out), path=lambda x: str(out / x), runner=NativeRunner("openroad"),
                          metrics={}, outputs={}, design=SimpleNamespace(top="bank"))
    proof = equiv.run(ctx, str(HERE / "bank.v"), str(net), "bank", lib, str(std),
                      jtag.TEST_HOLDS, ["tdo"], prefix="functional")
    if not proof["pass"]:
        raise SystemExit(proof)
    tap = dict(ports=[vars(p) for p in ports], pins=pins, mbist=spec)
    models = [str(hd / "verilog" / v) for v in ("primitives.v", "sky130_fd_sc_hd.v")]
    result = memory_replay.replay(ctx, tap, str(net), models + [str(HERE / "demo_ram.v")], 100, ["ram"])
    print(json.dumps(result, indent=2))
    if not result["pass"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
