"""Build and time a public synthetic example. No PDK or extracted OpenFrame data required."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from sipath.fingerprint import file_hash
from sipath.tools.openroad.session import NativeRunner
from sipath_sift import chip_timing as timing, chip_views
import timing_fixture


class Timing(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = self.root = Path(temp.name)
        timing_fixture.write(root)
        self.ctx = SimpleNamespace(dir=temp.name, path=lambda name: str(root / name), params={},
                                   runner=NativeRunner("openroad"), outputs={}, metrics={}, parent=None)
        self.release = {"assembly": "test", "chip_gds": "geometry", "gate_enable": "user_project/sift_jtag_41/B",
                        "io": dict(input_min_ns=5, input_max_ns=20, output_min_ns=-0.15, output_max_ns=20,
                                   input_transition_ns=0.1, load_pf=0.05, uncertainty_ns=0.02)}
        (root / "tester.json").write_text(json.dumps(self.release))
        files = {"chip_gds": {"digest": "geometry"}}
        for i, key in enumerate(timing.SOURCES):
            path = root / (key.replace(":", "_") + ".v")
            path.write_text(f"module spare{i}(); endmodule\n")
            files[key] = chip_views.record(path)
        files["frame_top"] = chip_views.record(root / "chip.v")
        self.data = dict(identity="test", files=files, wrapper_corners={})
        for corner in ("slow", "fast"):
            directory = root / corner
            directory.mkdir()
            shutil.copyfile(root / "demo.lib", directory / "pads.lib")
            shutil.copyfile(root / "chip.spef", directory / "chip.spef")
            self.data["wrapper_corners"][corner] = dict(liberty=chip_views.record(root / "std.lib"),
                                                        spef={"digest": "wrapper"})
        self.views = chip_views.index(self.data, root)

    def load(self, views):
        path = self.root / "index.json"
        path.write_text(json.dumps(views))
        return chip_views.load(self.data, str(path), file_hash(str(path)), [])

    def test_binding(self):
        self.assertEqual(self.load(self.views), self.views)
        for key in ("assembly", "chip_gds"):
            changed = dict(self.views, release={**self.release, key: "stale"})
            with self.assertRaisesRegex(ValueError, "does not match"):
                self.load(changed)
        with self.assertRaisesRegex(ValueError, "corners"):
            self.load(dict(self.views, corners={"slow": self.views["corners"]["slow"]}))
        test = self.root / "slow/chip.spef"
        test.write_text('*DESIGN "openframe_project_wrapper"\n')
        with self.assertRaisesRegex(ValueError, "changed"):
            self.load(self.views)
        with self.assertRaisesRegex(ValueError, "whole-chip"):
            self.load(chip_views.index(self.data, self.root))
        with self.assertRaisesRegex(ValueError, "digest"):
            chip_views.load(self.data, str(test), "stale", [])

    def test_inventory(self):
        valid = ("Found 1 unannotated drivers.\n gpio[0]\nFound 0 partially unannotated drivers.\n"
                 "SIFT_CHECKS\nWarning: There is 1 unconstrained endpoint.\n  gpio[11]\n")
        self.assertEqual(timing.inventory(valid)["outside_scope_unconstrained"], ["gpio[11]"])
        for old, new in [("gpio[0]", "gpio[9]"), ("gpio[11]", "gpio[13]"), ("gpio[11]", "user_project/ff/D"),
                         ("0 partially", "1 partially"), ("1 unconstrained", "2 unconstrained")]:
            with self.assertRaises(ValueError):
                timing.inventory(valid.replace(old, new))

    def test_missing_or_failed_mode(self):
        self.assertEqual(timing.summary({})["status"], "inconclusive")
        self.assertEqual(timing.summary({"one": {"tap": {"status": "passed"}}})["status"], "inconclusive")
        runs = {"one": {m: {"status": "passed"} for m in timing.MODES}}
        runs["one"]["capture"]["status"] = "failed"
        self.assertEqual(timing.summary(runs)["status"], "failed")

    def test_incomplete(self):
        timing.sift_chip_timing(self.ctx)
        result = self.ctx.outputs["checks"]["sift_chip_timing"]
        self.assertTrue(result["required"])
        self.assertEqual(result["status"], "inconclusive")
        with self.assertRaises(ValueError):
            chip_views.constraints({**self.release["io"], "input_min_ns": float("nan")})
        with self.assertRaises(ValueError):
            timing.grade("", {}, [], self.release["gate_enable"])

    def run_sta(self, views):
        evidence, results = [], {}
        timing.analyze(self.ctx, self.data, self.load(views), ["s0"], 100.0, evidence, results)
        self.assertEqual(len(evidence), 2 * 3 * 3)
        return timing.summary(results), results

    @unittest.skipUnless(shutil.which("sta"), "needs standalone OpenSTA")
    def test_external_timing(self):
        summary, results = self.run_sta(self.views)
        self.assertEqual(summary["status"], "passed", results["slow"])
        self.assertGreater(summary["worst_ns"]["hold"], 0)
        raw = (self.root / "slow_tap.log").read_text()
        paths = timing.scenarios(self.release, 100, ["s0"], "tap")[1]
        for broken in ["Warning 199: missing pad\n" + raw, raw.replace("gpio[9]", "gpio[5]"),
                       raw.replace("SIFT_PATH_hold_tdi", "SIFT_PATH_hold_tms"),
                       raw.replace("area1_gpio_pad[13]/OE_N", "wrong")]:
            with self.assertRaises(ValueError):
                timing.grade(broken, paths, ["s0"], self.release["gate_enable"])
        paths = results["fast"]["tap"]["setup"]
        self.assertEqual(set(paths), {"tms", "tdi", "tdo", "enable", "worst"})
        self.assertIn("scan0", results["slow"]["shift"]["hold"])
        self.assertIn("scan0", results["slow"]["capture"]["setup"])
        # A real setup violation caused by the external tester's arrival time.
        self.views["release"]["io"]["input_max_ns"] = 101
        summary, results = self.run_sta(self.views)
        self.assertEqual(summary["status"], "failed")
        self.assertLess(results["slow"]["tap"]["setup"]["tdi"], 0)
        self.views["release"]["io"].update(input_max_ns=20, input_min_ns=0)
        summary, results = self.run_sta(self.views)
        self.assertEqual(summary["status"], "failed")
        self.assertLess(results["fast"]["tap"]["hold"]["tms"], 0)
        self.views["release"]["io"]["input_min_ns"] = 5
        # A library with a different pad master cannot stand in for the frame.
        wrong = self.root / "slow/pads.lib"
        wrong.write_text(wrong.read_text().replace("cell(RX)", "cell(OTHER_RX)"))
        summary, results = self.run_sta(chip_views.index(self.data, self.root))
        self.assertEqual(summary["status"], "inconclusive")
        self.assertEqual(results["fast"]["tap"]["status"], "passed")
