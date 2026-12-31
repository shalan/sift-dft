import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from sipath.tools.openroad.session import NativeRunner
from sipath_sift import memory_replay as memory, replay, report
from test_mbist import EX, PINS, ROOT, SPEC, core, inserted, mbist, run_tap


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
        with tempfile.TemporaryDirectory() as d:  # two files of the model's name: neither is chosen
            files = [Path(d) / k / "demo_ram.v" for k in "ab"]
            for path in files:
                path.parent.mkdir()
                path.write_text("module demo_ram(); endmodule\n")
            self.assertEqual(memory.model(SimpleNamespace(rtl_data=files[:1]), SPEC), str(files[0]))
            with self.assertRaisesRegex(ValueError, "exactly one"):
                memory.model(SimpleNamespace(rtl_data=files), SPEC)

    def test_the_report_fails_with_the_memory_test(self):
        db = {"ports": {}, "chains": [], "flops": {"flops": 0, "scannable": 0, "excluded": 0},
              "jtag": {"mbist": SPEC, "cells": [], "pins": PINS}}
        bits, _, value = memory.sequence(SPEC)
        for log, status in ((f"SIFT_MBIST_BUSY 1\nSIFT_MBIST_RESULT {value:0{bits}b}\n", "passed"),
                            (f"SIFT_MBIST_BUSY 1\nSIFT_MBIST_RESULT {value | 4:0{bits}b}\n", "failed"), (None, "failed")):
            data = dict(memory.decode(SPEC, log), evidence=["x"], untested={"spare": "outside the selected binding"}) \
                if log else None
            with self.subTest(log=log):
                replayed = {"replayed": 0, "of": 0, "failed": 0, "simulator": "icarus", "mbist": data}
                verdict = report.verdict(db, None, replayed, None)
                self.assertEqual({n: s for n, s, _ in verdict["items"]}["SRAM MBIST"], status)
                self.assertEqual("Untested macro spare: outside the selected binding" in verdict["notes"], bool(log))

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
    def test_exported_svf_at_tap(self):
        # Check the exported 16x8 example's SVF subset independently of the generated bench.
        lines = [s for s in memory.svf(SPEC, 100).splitlines() if not s.startswith("!")]
        self.assertEqual(lines[:5], ["FREQUENCY 10000000 HZ;", "STATE RESET IDLE;", "ENDIR IDLE;",
                                    "ENDDR IDLE;", "SIR 4 TDI (6);"])
        self.assertEqual(lines[-1], "SIR 4 TDI (F);")
        commands, masks = ["ir(6);"], []
        for line in lines[5:-1]:
            if line == "RUNTEST 176 TCK;":
                commands.append("repeat(176) tick(0,0);")
                masks.append("wait")
                continue
            shift = re.fullmatch(r"SDR 56 TDI \(([0-9A-F]+)\)(?: TDO \(([0-9A-F]+)\) MASK \(([0-9A-F]+)\))?;", line)
            self.assertIsNotNone(shift, line)
            tdi, want, mask = shift.groups()
            commands.append(f"transfer(56'h{tdi},56);")
            masks.append(mask)
            if want:
                commands.append(f"if ((dr & 56'h{mask}) !== (56'h{want} & 56'h{mask})) "
                                '$fatal(1,"SVF compare failed %h",dr);')
        self.assertEqual(masks, [None, "1", "wait", "FFFFFFFFFFFFFF"])
        commands.append("if (dr !== 56'hB0000002) $fatal(1,\"expected done after 176 cycles\"); ir(15);")
        run_tap("\n".join(commands))

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_untested_inventory(self):
        mod, _ = core()
        tap = dict(ports=[vars(p) for p in mod.ports], pins=PINS, mbist=SPEC)
        with tempfile.TemporaryDirectory() as d:
            ctx = SimpleNamespace(dir=d, path=lambda name: str(Path(d) / name), design=SimpleNamespace(top="bank"),
                                  runner=NativeRunner("openroad"), metrics={}, outputs={})
            net = Path(d) / "net.v"
            net.write_text(inserted())
            models = [str(EX / "demo_ram.v"), *map(str, mbist.RTL.glob("*.v")), str(ROOT / "tests/rtl/mbist_tb.v")]
            result = memory.replay(ctx, tap, str(net), models, 100, ["ram", "spare_ram"])
            report = json.loads(Path(ctx.outputs["sift_mbist"]).read_text())
            self.assertTrue(result["pass"], result)
            self.assertEqual(report["instance"], "ram")
            self.assertEqual(report["untested"], result["untested"])
            self.assertEqual(set(report["untested"]), {"spare_ram"})
            self.assertTrue(report["untested"]["spare_ram"].strip())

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
