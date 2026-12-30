import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import yaml

from sipath.netlist import parse_verilog
from sipath_sift import config, edit, jtag, libmodel, mbist

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples/mbist"
EXT = yaml.safe_load((EX / "mbist.yaml").read_text())["extensions"]
SPEC = EXT["sift"]["mbist"]
PINS = {k: k for k in jtag.TEST_HOLDS} | {"tdo": "tdo"}


def core():
    return parse_verilog((EX / "bank.v").read_text(), "bank"), libmodel.load(str(EX / "demo_ram.lib"))


def inserted():
    mod, lib = core()
    ports = list(mod.ports)
    mem = mbist.bind(mod, lib, SPEC, ["clk"])
    mod.name = "bank_core"
    cells = jtag.plan(ports, {"clk"})
    scan = dict(clocks=["clk"], buffer=("BUF", "A", "X"), mux=("MUX", "A", "B", "S", "X"))
    text = jtag.wrapper("bank", mod.name, ports, cells, PINS, 1, scan, mem)
    return edit.write(mod) + text


class Binding(unittest.TestCase):
    def test_bad_binding(self):
        for change in (dict(width=4), dict(instance="missing"), dict(master="other"), dict(read_latency=0),
                       dict(mask_bits=1), dict(depth=0), dict(read_data="D", write_data="Q"),
                       dict(clock="CEN", enable_pin="CLK"), dict(address="mask"), dict(enable_pin="WEN")):
            mod, lib = core()
            before = edit.write(mod)
            with self.subTest(change=change), self.assertRaises(ValueError):
                mbist.bind(mod, lib, SPEC | change, ["clk"])
            self.assertEqual(edit.write(mod), before)
        with self.assertRaisesRegex(ValueError, "access: jtag"):
            config.settings(SimpleNamespace(extensions={"sift": {"mbist": SPEC}}))

    def test_macro_cut_includes_bus_members(self):
        from sipath_sift import cut
        from sipath_sift.netgraph import Graph
        mod, lib = core()
        _, pins = cut.build(Graph(mod, lib), [], {}, [], macros="cut")
        self.assertEqual(set(pins.mi), {f"ram.Q[{i}]" for i in range(8)})
        self.assertIn("ram.A[3]", pins.mo)
        self.assertIn("ram.MASKN[1]", pins.mo)

    def test_private_instruction(self):
        mod, _ = core()
        cells = jtag.plan(mod.ports, {"clk"})
        for enabled in (True, False):
            doc = jtag.bsdl("bank", mod.ports, cells, PINS, 1, scan=True, mbist=enabled)
            self.assertEqual("MBIST (0110)" in doc, enabled)
            self.assertIn("SCAN (0100)", doc)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_tap(self):
        with tempfile.TemporaryDirectory() as d:
            net = Path(d) / "bank.v"
            net.write_text(inserted())
            sim = str(Path(d) / "sim")
            subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", sim, net, EX / "demo_ram.v",
                            *mbist.RTL.glob("*.v"), ROOT / "tests/rtl/mbist_tb.v"], check=True)
            for fault in range(4):
                log = subprocess.check_output(["vvp", sim, f"+fault={fault}"], text=True, timeout=10)
                self.assertIn("MBIST_SUCCESS", log)
