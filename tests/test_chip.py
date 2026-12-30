"""Exercise a real TAP through external pads, with and without frame faults."""
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import yaml
from sipath import templates
from sipath.tools.openroad.session import NativeRunner
from sipath_sift import chip, jtag

SHIFTS = [(0x803c, 0, 0), (0x4066, 0xc8d, 0xfff), (0, 0x644, 0xfff)]


class Chip(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ctx = SimpleNamespace(dir=temp.name, path=lambda name: str(self.root / name),
                                   runner=NativeRunner("openroad"), metrics={}, outputs={}, parent=None)

    def test_opt_in(self):
        template = templates.get("openframe_sift")
        for opt in (False, True):
            out = self.root / str(opt)
            template.render(str(out), {"chip_replay": opt})
            flow = yaml.safe_load((out / "design.yaml").read_text())["flow"]
            self.assertEqual(flow[-1]["step"], "sift_chip_replay" if opt else "integrate")
            if opt:
                self.assertEqual(flow[-2]["variants"], [{"assembly_views": True}])
        with self.assertRaises(ValueError):
            template.values({"chip_replay": True, "inputs": 3})

    def test_missing_handoff_blocks_pass(self):
        chip.sift_chip_replay(self.ctx)
        result = self.ctx.outputs["checks"]["sift_chip_replay"]
        self.assertTrue(result["required"])
        self.assertEqual(result["status"], "inconclusive")

    def test_diagnostic_after_success(self):
        for line in ("Assertion failed at pad.sv:15", "** Fatal: invalid drive", "pad.v:9: error: unconnected pin"):
            result = chip.grade("CHIP_RESULT patterns=2 bits=24 clocks=244\n" + line + "\nERROR: later", SHIFTS)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["first_diagnostic"], line)

    def test_svf(self):
        streams = dict(length=16, tdi=["1" + "0"*15, "0"*16], tdo=["X"*16, "X1" + "0"*14])
        svf = jtag.svf("starter", streams)
        self.assertEqual(chip.vectors(svf, 1, 100), [(1, 0, 0), (0, 2, 0xfffe)])
        for broken in (svf.replace("fffe", "0000"), svf.replace("16", "15"), svf[:-8],
                       svf.replace("TDI (4)", "TDI (5)"), svf + "RUNTEST 3 TCK;"):
            with self.assertRaises(ValueError):
                chip.vectors(broken, 1, 100)
        with self.assertRaises(ValueError):
            chip.vectors(svf, 2, 100)
        with self.assertRaises(ValueError):
            chip.grade("CHIP_RESULT patterns=2 bits=0 clocks=244", SHIFTS)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_pads(self):
        fixture = Path(__file__).with_name("rtl").joinpath("chip_fixture.v").read_text()
        frame, wrapper = fixture.split("module core_wrapper")
        top, core = self.root / "frame.v", self.root / "core.v"
        core.write_text("module core_wrapper" + wrapper)
        data = {"files": {k: {"path": str(v)} for k, v in
                          [("frame_top", top), ("frame_io", jtag.RTL), ("powered_wrapper", core)]}}

        def simulate(source, shifts=SHIFTS):
            top.write_text(source)
            return chip.simulate(self.ctx, data, shifts, 100, [])

        baseline = simulate(frame)
        self.assertEqual(baseline["status"], "passed", baseline)
        self.assertEqual(baseline["compared_bits"], 24)
        for task in ('$error("pad assertion failed"); $error("later");', '$fatal(1, "pad assertion failed");'):
            fault = simulate(frame.replace("endmodule", f"initial begin {task} end\nendmodule", 1))
            self.assertEqual(fault["status"], "failed", fault)
            self.assertIn("pad assertion failed", fault["first_diagnostic"])
            log = (self.root / "replay.log").read_text()
            if "$error" in task:
                self.assertIn("# exit 0", log)
                self.assertIn("CHIP_RESULT patterns=2 bits=24 clocks=244", log)
        for old, new in [("tms = gpio[10], tdi = gpio[11]", "tms = gpio[11], tdi = gpio[10]"),
                         ("tck = gpio[9]", "tck = 1'b0"), ("= en ?", "= !en ?")]:
            with self.subTest(fault=new):
                fault = simulate(frame.replace(old, new))
                self.assertEqual(fault["status"], "failed", fault)
                self.assertIn("gpio[13]", fault["first_failure"]["check"])
        bad = simulate(frame, [*SHIFTS[:-1], (0, 0x645, 0xfff)])
        self.assertEqual((bad["first_failure"]["vector"], bad["first_failure"]["bit"]), (1, 0))
        self.assertEqual(simulate(frame), baseline)
