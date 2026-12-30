import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from sipath.tools.openroad.session import NativeRunner
from sipath_sift import memory_replay as memory, replay
from test_mbist import EX, PINS, ROOT, SPEC, core, inserted, mbist


class MemoryReplay(unittest.TestCase):
    def test_required_evidence(self):
        bits, cycles, value = memory.sequence(SPEC)
        good = f"SIFT_MBIST_BUSY 1\nSIFT_MBIST_RESULT {value:0{bits}b}\n"
        self.assertTrue(memory.decode(SPEC, good)["pass"])
        for line in ("ERROR: model.v:5: invalid data", "FATAL: ram.v:1: stopped", "** Error: invalid address",
                     "Assertion failed at tb:12", "assertion read_valid failed", "%Error: bad write"):
            result = memory.decode(SPEC, good + line + "\nERROR: later\n")
            self.assertFalse(result["pass"])
            self.assertEqual(result["first_diagnostic"], line)
        self.assertTrue(memory.decode(SPEC, "Warning: 0 errors\n" + good)["pass"])
        for bad in ("", good + good, good.replace("BUSY 1", "BUSY 0"),
                    good[:-2] + "x\n", good[:-2] + "1\n",
                    good.replace(f"{value:0{bits}b}", f"{2:0{bits}b}")):
            self.assertFalse(memory.decode(SPEC, bad)["pass"])
        logic = dict(replayed=1, failed=0, simulator="icarus", of=1)
        for data in (None, {}, {"instance": "ram", "pass": True}, memory.decode(SPEC, "")):
            checks = replay.checks(dict(logic, mbist=data), "results.json")
            self.assertEqual(checks["sift_mbist"]["status"], "failed")
            self.assertTrue(checks["sift_mbist"]["required"])
            self.assertEqual(checks["sift_scan_replay"]["status"], "passed")
        with self.assertRaises(ValueError):
            memory.model(SimpleNamespace(rtl_data=[]), SPEC)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_model_errors_override_success(self):
        mod, _ = core()
        tap = dict(ports=[vars(p) for p in mod.ports], pins=PINS, mbist=SPEC)
        with tempfile.TemporaryDirectory() as d:
            ctx = SimpleNamespace(dir=d, path=lambda name: str(Path(d) / name), design=SimpleNamespace(top="bank"),
                                  runner=NativeRunner("openroad"), metrics={}, outputs={})
            net, model = Path(d) / "net.v", Path(d) / "ram.v"
            net.write_text(inserted())
            for last in ('$error("later");', '$fatal(1, "later");'):
                model.write_text((EX / "demo_ram.v").read_text().replace(
                    "endmodule", 'initial begin $error("first fault"); repeat (20) $display("extra"); '
                    + last + ' end\nendmodule'))
                result = memory.replay(ctx, tap, str(net), [str(model), *map(str, mbist.RTL.glob("*.v")),
                                       str(ROOT / "tests/rtl/mbist_tb.v")], 100, ["ram"])
                log = Path(ctx.path("sift_mbist.log")).read_text()
                if "$error" in last:
                    bits, _, value = memory.sequence(SPEC)
                    self.assertIn(f"SIFT_MBIST_RESULT {value:0{bits}b}", log)
                report = json.loads(Path(ctx.outputs["sift_mbist"]).read_text())
                self.assertFalse(result["pass"])
                self.assertFalse(report["pass"])
                self.assertFalse(ctx.metrics["sift_mbist_pass"])
                self.assertIn("first fault", report["first_diagnostic"])
                self.assertIn("first fault", memory.summary(result))

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_generated_vectors(self):
        mod, _ = core()
        tap = dict(ports=[vars(p) for p in mod.ports], pins=PINS, mbist=SPEC)
        with tempfile.TemporaryDirectory() as d:
            net, tb, sim = [Path(d) / name for name in ("net.v", "bench.v", "sim")]
            net.write_text(inserted())
            tb.write_text(memory.testbench("bank", tap, 100))
            subprocess.run(["iverilog", "-g2012", "-s", "sift_mbist_tb", "-o", sim, tb, net,
                            EX / "demo_ram.v", *mbist.RTL.glob("*.v"), ROOT / "tests/rtl/mbist_tb.v"], check=True)
            for fault, expected in enumerate([None, (7, 255, 254), (7, 0, 1), (15, 0, 255)]):
                log = subprocess.check_output(["vvp", sim, f"+fault={fault}"], text=True, timeout=10)
                result = memory.decode(SPEC, log)
                self.assertEqual(result["pass"], fault == 0)
                self.assertEqual(result["cycles"], 176)
                if expected:
                    self.assertEqual(tuple(result["first_failure"].values()), expected)
        self.assertIn("RUNTEST 176 TCK;", memory.svf(SPEC, 100))
