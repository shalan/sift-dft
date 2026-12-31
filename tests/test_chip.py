"""Exercise a real TAP through external pads, with and without frame faults."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import yaml
from sipath import templates
from sipath.fingerprint import file_hash
from sipath.tools.openroad.session import NativeRunner
from sipath_sift import chip, jtag

SHIFTS = [(0x803c, 0, 0), (0x4066, 0xc8d, 0xfff), (0, 0x644, 0xfff)]


def starter():
    """Expected OpenFrame handoff and SiFT database for the uncompressed 4x4 example."""
    pads = {f"gpio[{i}]": dict(input=f"gpio_in[{i}]", output=f"gpio_out[{i}]", enable_low=f"gpio_oeb[{i}]")
            for i in range(14)}
    data = dict(identity="test", top="caravel_openframe", wrapper="openframe_project_wrapper",
                pads=pads, assumptions=[], wrapper_qualification={"status": "qualified"})
    tap = dict(pins=dict(chip.PINS), idcode=1, cells=[dict(bit=bit) for bit in chip.CELLS])
    db = dict(jtag=tap, chains=[dict(length=8, cells=[f"s{i}" for i in range(8)])], ports=dict(virtual=True))
    return data, db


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

    def test_bad_pad_map_blocks_step(self):
        data, db = starter()
        chip.validate(data, db)
        data["pads"]["gpio[10]"]["input"] = "gpio_in[11]"
        assembly = SimpleNamespace(current=lambda ctx: data)
        with mock.patch.dict("sys.modules", {"sipath.assembly": assembly}), \
                mock.patch.object(chip, "producer", return_value=(None, db)) as producer, \
                mock.patch.object(chip, "simulate") as simulate:
            chip.sift_chip_replay(self.ctx)
            check = self.ctx.outputs["checks"]["sift_chip_replay"]
            self.assertEqual(check["status"], "inconclusive")
            self.assertIn("incorrect assembly map at gpio[10]", check["detail"])
            producer.assert_called_once_with(self.ctx, "sift_db")
            simulate.assert_not_called()

    def test_nonzero_wrong_bit_counts(self):
        for bits in (1, 23, 25):
            with self.subTest(bits=bits), self.assertRaisesRegex(ValueError, "incomplete chip replay"):
                chip.grade(f"CHIP_RESULT patterns=2 bits={bits} clocks=244", SHIFTS)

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

    def pad_fixture(self):
        fixture = Path(__file__).with_name("rtl").joinpath("chip_fixture.v").read_text()
        frame, wrapper = fixture.split("module core_wrapper")
        top, core = self.root / "frame.v", self.root / "core.v"
        core.write_text("module core_wrapper" + wrapper)
        data = {"files": {k: {"path": str(v)} for k, v in
                          [("frame_top", top), ("frame_io", jtag.RTL), ("powered_wrapper", core)]}}

        def simulate(source, shifts=SHIFTS):
            top.write_text(source)
            return chip.simulate(self.ctx, data, shifts, 100, [])

        return frame, simulate

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_transient_release_fault(self):
        # Keep shift data and final idle correct but drive TDO between shifts while TMS is high.
        frame, simulate = self.pad_fixture()
        fault = simulate(frame.replace("en ? tdo : 1'bz", "en ? tdo : (tms ? 1'b0 : 1'bz)"))
        self.assertEqual(fault["status"], "failed", fault)
        self.assertEqual(fault["first_failure"]["check"], "gpio[13]-release")

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_pads(self):
        frame, simulate = self.pad_fixture()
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

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_each_pad_function(self):
        # One dead connection per check of the bench. The functional pads matter as much as the TAP's.
        frame, simulate = self.pad_fixture()
        for old, new, check in [("gpio[8:5], tck", "{open, gpio[7:5]}, tck", "gpio[8:5]-extest"),
                                ("gpio[8:5], tck", "{gpio[8:6], open}, tck", "gpio[8:5]-update"),
                                ("wrapper(gpio[0],", "wrapper(1'b0,", "gpio[8:5]-functional"),
                                ("gpio[0], resetb,", "gpio[0], 1'b1,", "gpio[13]-data"),
                                ("gpio[12], tdo", "1'b1, tdo", "gpio[13]-release"),
                                ("en ? tdo", "1'b0 ? tdo", "gpio[13]-drive")]:
            broken = frame.replace(old, new)
            self.assertNotEqual(broken, frame)
            if "open" in new:  # the pad of the last case is stuck at 1, the level EXTEST asks of it first
                broken = broken.replace("wire tdo, en;", "wire tdo, en, open;" + (
                    " assign gpio[5] = 1'b1;" if new.startswith("{gpio") else ""))
            with self.subTest(fault=new):
                fault = simulate(broken)
                self.assertEqual(fault["status"], "failed", fault)
                self.assertEqual(fault["first_failure"]["check"], check)

    def test_starter_contract(self):
        for change in (dict(jtag=dict(idcode=2)), dict(jtag=dict(pins=dict(chip.PINS, tdo="gpio_out[12]"))),
                       dict(jtag=dict(cells=[])), dict(occ={"cells": ["x"]}), dict(compress={"added": []}, occ={}),
                       dict(chains=[dict(length=4), dict(length=4)]), dict(ports={})):
            data, db = starter()
            db.update({k: {**db[k], **v} if k == "jtag" else v for k, v in change.items()})
            if "compress" in change:
                db["compress"] = {"mask": "m"}
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "uncompressed 4x4"):
                chip.validate(data, db)

    def test_result_count_and_garbled_failure(self):
        good = "CHIP_RESULT patterns=2 bits=24 clocks=244\n"
        self.assertEqual(chip.grade(good, SHIFTS)["status"], "passed")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            chip.grade(good.replace("244", "223"), SHIFTS)
        for log in (good + good, "CHIP_FAIL check=\n" + good):
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                chip.grade(log, SHIFTS)

    def test_only_recorded_passing_evidence_is_replayed(self):
        data, db = starter()
        paths = {k: self.root / f"{k}.json" for k in ("sift_db", "patterns", "sift_replay", "other")}
        svf = self.root / "scan.svf"
        svf.write_text("svf")
        scan = dict(svf=str(svf), of=2, replayed=2, failed=0, length=16)

        def step(scan=scan, spoil=None):
            for key, content in (("sift_db", db), ("patterns", {"patterns": [0, 1]}),
                                 ("sift_replay", {"jtag_scan": scan}), ("other", {})):
                paths[key].write_text(json.dumps(content))
            files = [*paths.values(), svf]
            self.ctx.parent = SimpleNamespace(
                id="upstream.0", dir=str(self.root), parent=None, outputs={k: str(p) for k, p in paths.items()},
                artifacts={str(p): file_hash(str(p)) for p in files})
            if spoil:
                spoil(self.ctx.parent.artifacts)
            self.ctx.design = SimpleNamespace(extensions={})
            assembly = SimpleNamespace(current=lambda ctx: data)
            passed = dict(status="passed", detail="", replayed=2)
            with mock.patch.dict("sys.modules", {"sipath.assembly": assembly}), \
                    mock.patch.object(chip, "vectors", return_value=SHIFTS), \
                    mock.patch.object(chip, "simulate", return_value=passed) as simulate:
                chip.sift_chip_replay(self.ctx)
            return self.ctx.outputs["checks"]["sift_chip_replay"], simulate.called

        check, ran = step()
        self.assertEqual((check["status"], check["required"], ran), ("passed", True, True), check)
        for bad in (dict(replayed=0), dict(failed=1), dict(of=3), dict(length=15)):
            with self.subTest(scan=bad):
                check, ran = step({**scan, **bad})
                self.assertEqual((check["status"], ran), ("inconclusive", False), check)
        for name, spoil in (("svf changed", lambda a: svf.write_text("other")),
                            ("svf unrecorded", lambda a: a.pop(str(svf))),
                            ("database unrecorded", lambda a: a.pop(str(paths["sift_db"]))),
                            ("other output changed", lambda a: paths["other"].write_text("[]"))):
            with self.subTest(evidence=name):
                svf.write_text("svf")
                check, ran = step(spoil=spoil)
                self.assertEqual((check["status"], ran), ("inconclusive", False), check)
