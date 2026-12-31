import copy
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


def inserted(spec=SPEC):
    mod, lib = core()
    ports = list(mod.ports)
    mem = mbist.bind(mod, lib, spec, ["clk"]) if spec is not None else None
    mod.name = "bank_core"
    cells = jtag.plan(ports, {"clk"})
    scan = dict(clocks=["clk"], buffer=("BUF", "A", "X"), mux=("MUX", "A", "B", "S", "X"))
    text = jtag.wrapper("bank", mod.name, ports, cells, PINS, 1, scan, mem)
    return edit.write(mod) + text


def run_tap(stimulus, spec=SPEC, model=None):
    """Run additional pin-level scenarios on the same bank and TAP tasks as the fault tests."""
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        net, ram, sim = root / "net.v", root / "ram.v", root / "sim"
        net.write_text(inserted(spec))
        ram.write_text(model if model is not None else (EX / "demo_ram.v").read_text())
        (root / "stimulus.vh").write_text(stimulus)
        subprocess.run(["iverilog", "-g2012", "-s", "tb", "-DMBIST_STIMULUS", "-I", d,
                        "-o", sim, net, ram, *mbist.RTL.glob("*.v"), ROOT / "tests/rtl/mbist_tb.v"], check=True)
        result = subprocess.run(["vvp", "-n", sim], text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=10)
        if result.returncode or "ERROR:" in result.stdout or "MBIST_SUCCESS" not in result.stdout:
            raise AssertionError(result.stdout)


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

    def reject(self, mod, lib, spec, pin):
        before = copy.deepcopy(mod)
        with self.assertRaisesRegex(ValueError, pin):
            mbist.bind(mod, lib, spec, ["clk"])
        self.assertEqual(mod, before)

    def test_mask_absent_from_both_netlist_and_config(self):
        spec = {k: v for k, v in SPEC.items() if not k.startswith("mask")}
        mod, lib = core()
        pins = mod.instances[0].conns
        for bit in ("MASKN[0]", "MASKN[1]"):
            del pins[bit]
        self.reject(mod, lib, spec, "MASKN")
        pins["MASKN[0]"] = "1'b0"
        self.reject(mod, lib, spec, "MASKN")
        pins["MASKN[1]"] = "mask_n[1]"
        self.reject(mod, lib, spec, "MASKN")
        pins["MASKN[1]"] = "1'b0"
        mbist.bind(mod, lib, spec, ["clk"])

    def test_unconfigured_auxiliary_input(self):
        mod, _ = core()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ram.lib"
            path.write_text((EX / "demo_ram.lib").read_text().replace(
                "pin(CLK)", "pin(SLEEP) { direction : input; } pin(CLK)"))
            lib = libmodel.load(str(path))
        self.reject(mod, lib, SPEC, "SLEEP")
        for net in ("ce_n", "", "1'bx", "1'bz", "floating"):
            mod.instances[0].conns["SLEEP"] = net
            self.reject(mod, lib, SPEC, "SLEEP")
        mod.instances[0].conns["SLEEP"] = "1'b0"
        mbist.bind(mod, lib, SPEC, ["clk"])

    def test_validate_each_bit_and_liberty_width_before_binding(self):
        for bit in ("D[3]", "A[0]", "MASKN[1]", "Q[7]"):
            mod, lib = core()
            del mod.instances[0].conns[bit]
            self.reject(mod, lib, SPEC, bit.split("[")[0])
        for net in ("floating", "1'bx", "1'bz", ""):
            mod, lib = core()
            mod.instances[0].conns["D[2]"] = net
            self.reject(mod, lib, SPEC, "D")
        mod, lib = core()
        del mod.instances[0].conns["MASKN[1]"]
        self.reject(mod, lib, SPEC | {"mask_bits": 1}, "MASKN")
        mod, lib = core()
        lib = copy.deepcopy(lib)
        bus = lib["demo_ram"].pins["D"]
        bus["shape"] = {"bit_from": "8", "bit_to": "1", "bit_width": "8"}
        self.reject(mod, lib, SPEC, "D")
        bus["shape"] = {}
        self.reject(mod, lib, SPEC, "D")
        bus["members"] = [(f"D[{i}]", "input") for i in range(8)]
        mbist.bind(mod, lib, SPEC, ["clk"])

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
    def test_active_high_write(self):
        model = (EX / "demo_ram.v").read_text()
        self.assertIn("if (!WEN)", model)
        run_tap("""
            ir(6); transfer(8'ha5,56); repeat(176) tick(0,0); transfer(0,56);
            if (dr !== 56'hb0000002) $fatal(1,"active-high write status %h",dr);
        """, spec=SPEC | {"write_low": False}, model=model.replace("if (!WEN)", "if (WEN)"))

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_deselect_while_busy(self):
        run_tap("""
            ir(6); transfer(8'ha5,56); repeat(10) tick(0,0);
            ir(15); repeat(200) tick(0,0); ir(6); transfer(0,56);
            if (dr[3:0] !== 4'b1000) $fatal(1,"deselection did not abort, status %h",dr);
            ir(15); functional;
        """)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_disabled_instruction_bypasses(self):
        # With no MBIST port, opcode 0110 must shift through the one-bit BYPASS register.
        run_tap("""
            ir(6); transfer(16'h9683,17);
            if (dr[16:0] !== {16'h9683,1'b0}) $fatal(1,"expected BYPASS, got %h",dr);
        """, spec=None)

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
