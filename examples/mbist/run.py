"""Insert MBIST with sift_prep, prove equivalence and replay through the mapped TAP."""
import argparse
import json
from pathlib import Path

import yaml
from sipath import pdk
from sipath.design import Design
from sipath.scheduler import Ctx
from sipath.tools.openroad.session import NativeRunner

from sipath_sift import config, db, equiv, jtag, memory_replay, replay, steps

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--sky130", type=Path, default=Path.home() / ".ciel/sky130A")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    sky = args.sky130.absolute()
    kit = pdk.load("sky130A", pdk_root=str(sky.parent), variant=sky.name)
    settings = yaml.safe_load((HERE / "mbist.yaml").read_text())
    sdc = out / "bank.sdc"
    sdc.write_text("create_clock -name clk -period 20 [get_ports clk]\n"
                   "create_clock -name tck -period 100 [get_ports tck]\n"
                   "set_clock_groups -asynchronous -group clk -group tck\n")
    design = Design("bank", "bank", str(HERE / "bank.v"), str(sdc), "macro", clock_nets=["sift_c_clk"],
                    extra_libs=[str(HERE / "demo_ram.lib")], extensions=settings["extensions"],
                    rtl_data=[str(HERE / name) for name in settings["rtl_data"]])
    ctx = Ctx(None, design, kit, {}, str(out), None, None, runner=NativeRunner("openroad"))
    steps.sift_prep(ctx)
    tap = db.from_ctx(ctx)["jtag"]
    net = ctx.outputs["netlist"]
    proof = equiv.run(ctx, design.netlist, net, design.top, steps.library(ctx), steps.liberty_files(ctx)[0],
                      jtag.TEST_HOLDS, ["tdo"], prefix="functional")
    if not proof["pass"]:
        raise SystemExit(proof)
    period = float(config.settings(design)["tap"]["tck_period"])
    result = memory_replay.replay(ctx, tap, net, replay.cell_models(ctx), period, ["ram"])
    print(json.dumps(result, indent=2))
    if not result["pass"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
