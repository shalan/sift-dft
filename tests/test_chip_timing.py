"""Build and time a public synthetic example. No PDK or extracted OpenFrame data required."""
import json
import shutil
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

from sipath.fingerprint import file_hash
from sipath.tools.openroad.session import NativeRunner
from sipath_sift import chip_timing as timing, chip_views
from test_chip import starter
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

    def test_pad_replay_gates_timing(self):
        # Use recorded artifacts, including a stale "passed" verdict from a pre-fix grader.
        compile_log, run_log, replay = (self.root / key for key in ("compile.log", "replay.log", "replay.json"))
        compile_log.write_text("compiled\n")
        node = self.ctx.parent = SimpleNamespace(dir=str(self.root), outputs={"sift_chip_replay": str(replay)})
        assembly = SimpleNamespace(current=lambda ctx: self.data)
        result = "CHIP_RESULT patterns=2 bits=24 clocks=244\n"
        error = "ERROR: pad.v:12: output assertion failed\n"
        for status, log, wrapper, reason, identity, recorded in [
                ("failed", error + result, "qualified", "need passing pad replay", "test", True),
                ("passed", error + result, "qualified", "pad replay diagnostic", "test", True),
                ("passed", result, "functional_only", "wrapper signoff incomplete", "test", True),
                ("passed", result, "qualified", "need passing pad replay", "another assembly", True),
                ("passed", result, "qualified", "missing recorded pad replay evidence", "test", False)]:
            run_log.write_text(log)
            replay.write_text(json.dumps({"status": status, "assembly": identity}))
            node.artifacts = {str(p): file_hash(str(p)) for p in (compile_log, run_log, replay)
                              if recorded or p != run_log}
            self.data["wrapper_qualification"] = {"status": wrapper}
            with self.subTest(reason=reason, identity=identity), \
                    mock.patch.dict("sys.modules", {"sipath.assembly": assembly}), \
                    mock.patch.object(timing, "analyze") as analyze:
                timing.sift_chip_timing(self.ctx)
                check = self.ctx.outputs["checks"]["sift_chip_timing"]
                self.assertEqual(check["status"], "inconclusive")
                self.assertIn(reason, check["detail"])
                self.assertFalse(self.ctx.metrics["sift_chip_timing_pass"])
                analyze.assert_not_called()

    @unittest.skipUnless(shutil.which("sta"), "needs standalone OpenSTA")
    def test_complete_synthetic_timing_step(self):
        # Drive the registered step with recorded upstream evidence and an eight-cell scan fixture.
        data, db = starter()
        self.data.update(data)
        cells = db["chains"][0]["cells"]
        top = self.root / "chip.v"
        top.write_text(timing_fixture.netlist(len(cells)))
        self.data["files"]["frame_top"] = chip_views.record(top)
        for corner in self.data["wrapper_corners"]:
            (self.root / corner / "chip.spef").write_text(timing_fixture.spef(len(cells)))
        index = self.root / "index.json"
        index.write_text(json.dumps(chip_views.index(self.data, self.root)))
        self.ctx.params.update(views=str(index), digest=file_hash(str(index)))

        replay, database = self.root / "replay.json", self.root / "sift.json"
        replay.write_text(json.dumps(dict(status="passed", assembly=data["identity"], tck_period_ns=100)))
        database.write_text(json.dumps(db))
        compile_log, run_log = self.root / "compile.log", self.root / "replay.log"
        compile_log.write_text("compiled\n")
        run_log.write_text("CHIP_RESULT patterns=3 bits=36 clocks=265\n")
        self.ctx.parent = SimpleNamespace(
            dir=str(self.root), outputs={"sift_chip_replay": str(replay), "sift_db": str(database)},
            artifacts={str(p): file_hash(str(p)) for p in (compile_log, run_log, replay, database)})
        assembly = SimpleNamespace(current=lambda ctx: self.data)
        with mock.patch.dict("sys.modules", {"sipath.assembly": assembly}):
            timing.sift_chip_timing(self.ctx)

        result = json.loads(Path(self.ctx.outputs["sift_chip_timing"]).read_text())
        self.assertEqual(result["status"], "passed", result["detail"])
        self.assertTrue(self.ctx.metrics["sift_chip_timing_pass"])
        self.assertEqual(set(result["corners"]), {"slow", "fast"})
        for modes in result["corners"].values():
            self.assertEqual(set(modes), {"tap", "shift", "capture"})
            for check in ("setup", "hold"):
                for arc in timing.TDO_ARCS:
                    self.assertGreater(modes["tap"][check][arc], 0)
                for mode in ("shift", "capture"):
                    for i in range(8):
                        self.assertGreaterEqual(modes[mode][check][f"scan{i}"], 0)

    def run_sta(self, views):
        evidence, results = [], {}
        timing.analyze(self.ctx, self.data, self.load(views), ["s0"], 100.0, evidence, results)
        self.assertEqual(len(evidence), 2 * 3 * 3)
        return timing.summary(results), results

    @unittest.skipUnless(shutil.which("sta"), "needs standalone OpenSTA")
    def test_missing_or_invalid_three_state_arcs(self):
        good = timing_fixture.library()
        for model, expected in [
                (timing_fixture.library(enable=None), "enable"),
                (timing_fixture.library(release=None), "release"),
                (good.replace("three_state_disable", "combinational"), "TDO"),
                (good.replace("negative_unate", "positive_unate"), "transition"),
                (good.replace(timing_fixture.arc("OE_N", "three_state_disable"),
                              timing_fixture.arc("OE_N", "three_state_disable").replace(
                                  'cell_rise (scalar) { values("0.25"); }', '')), "diagnostics")]:
            with self.subTest(expected=expected):
                (self.root / "slow/pads.lib").write_text(model)
                summary, results = self.run_sta(chip_views.index(self.data, self.root))
                self.assertEqual(summary["status"], "inconclusive")
                self.assertEqual(results["fast"]["tap"]["status"], "passed")
                self.assertIn(expected, results["slow"]["tap"]["reason"])

    @unittest.skipUnless(shutil.which("sta"), "needs standalone OpenSTA")
    def test_bidirectional_pad(self):
        # The pads of the real frame: an inout pin, conditional arcs and a zero default fanout load.
        for corner in ("slow", "fast"):
            (self.root / corner / "pads.lib").write_text(timing_fixture.library(bidirectional=True))
        summary, results = self.run_sta(chip_views.index(self.data, self.root))
        self.assertEqual(summary["status"], "passed", results["slow"]["tap"])
        log = (self.root / "slow_tap.log").read_text()
        for seen in ("PAD driver tristate enable", "Condition: !SLOW", "Disabled by constant",
                     "default_fanout_load is 0.0"):
            self.assertIn(seen, log)
        # Without the release arc, or with arcs only for the mode that the netlist ties off.
        for broken, missing in ((dict(release=None), "release"), (dict(when_arcs=("SLOW",)), "enable")):
            (self.root / "slow/pads.lib").write_text(timing_fixture.library(bidirectional=True, **broken))
            with self.subTest(broken=broken):
                summary, results = self.run_sta(chip_views.index(self.data, self.root))
                self.assertEqual(summary["status"], "inconclusive")
                self.assertIn("missing TDO three-state arcs", results["slow"]["tap"]["reason"])
                self.assertIn(missing, results["slow"]["tap"]["reason"])

    def test_scan_modes_time_different_pins(self):
        (shift, to_scd), (capture, to_d) = (timing.scenarios(self.release, 100, ["s0"], mode)
                                            for mode in ("shift", "capture"))
        self.assertIn("set_case_analysis 1 [get_pins {user_project/s0/SCE}]", shift)
        self.assertIn("set_case_analysis 0 [get_pins {user_project/s0/SCE}]", capture)
        self.assertEqual((to_scd["scan0"], to_d["scan0"]),
                         ("-to [get_pins {user_project/s0/SCD}]", "-to [get_pins {user_project/s0/D}]"))
        for text in (shift, capture):
            self.assertIn("set_clock_uncertainty 0.02 [get_clocks external_tck]", text)

    def test_release_contract(self):
        for change in (dict(input_min_ns=21), dict(output_min_ns=21), dict(load_pf=0), dict(uncertainty_ns=-1),
                       dict(load_pf="0.05"), dict(spare=1)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                chip_views.constraints({**self.release["io"], **change})
        for gate in ("user_project/sift_jtag_41/X", "user_project/other/B", "padframe/sift_jtag_41/B"):
            with self.subTest(gate=gate), self.assertRaisesRegex(ValueError, "enable pin"):
                self.load(dict(self.views, release={**self.release, "gate_enable": gate}))
        wrapper = self.data["wrapper_corners"]["slow"]
        for key, value in (("spef", self.views["corners"]["slow"]["spef"]), ("liberty", {"digest": "other"})):
            with self.subTest(wrapper=key), mock.patch.dict(wrapper, {key: value}), \
                    self.assertRaisesRegex(ValueError, "wrong timing scope"):
                self.load(self.views)

    @unittest.skipUnless(shutil.which("sta"), "needs standalone OpenSTA")
    def test_independent_three_state_limits(self):
        for role, transitions in (("enable", ("Z1", "Z0")), ("release", ("0Z", "1Z"))):
            other = "release" if role == "enable" else "enable"
            for i, transition in enumerate(transitions):
                check, delay = ("setup", 120) if i == 0 else ("hold", 0.001)
                values = [0.25, 0.25]
                values[i] = delay
                with self.subTest(role=role, check=check):
                    (self.root / "slow/pads.lib").write_text(timing_fixture.library(**{role: tuple(values)}))
                    views = chip_views.index(self.data, self.root)
                    views["release"]["io"]["output_min_ns"] = -1.4
                    summary, results = self.run_sta(views)
                    tap = results["slow"]["tap"]
                    self.assertEqual(summary["status"], "failed")
                    self.assertLess(tap[check][role], 0)
                    self.assertGreater(tap[check][other], 0)
                    self.assertLess(tap[check][role + "_" + transition], 0)
                    self.assertGreater(tap[check][role + "_" + transitions[1-i]], 0)
                    self.assertIn(f"{role}_{transition} {check}", tap["violations"])
                    self.assertEqual(results["fast"]["tap"]["status"], "passed")

    @unittest.skipUnless(shutil.which("sta"), "needs standalone OpenSTA")
    def test_external_timing(self):
        summary, results = self.run_sta(self.views)
        self.assertEqual(summary["status"], "passed", results["slow"])
        self.assertGreater(summary["worst_ns"]["hold"], 0)
        raw = (self.root / "slow_tap.log").read_text()
        paths = timing.scenarios(self.release, 100, ["s0"], "tap")[1]
        for broken in ["Warning 199: missing pad\n" + raw, raw.replace("gpio[9]", "gpio[5]"),
                       raw.replace("SIFT_PATH_hold_tdi", "SIFT_PATH_hold_tms"),
                       raw.replace("SIFT_PATH_setup_release_0Z", "SIFT_PATH_setup_enable_Z1"),
                       raw.replace("SIFT_PATH_hold_enable_Z0", "SIFT_PATH_hold_release_1Z"),
                       raw.replace("v -> Z1", "^ -> Z1"), raw.replace("^ -> 0Z", "^ -> 1Z"),
                       raw.replace("area1_gpio_pad[13]/OE_N", "wrong"),
                       raw.replace("\nuser_project/s0/CLK\n", "\n"), raw.replace(" time 1ns", " time 1ps")]:
            with self.assertRaises(ValueError):
                timing.grade(broken, paths, ["s0"], self.release["gate_enable"])
        paths = results["fast"]["tap"]["setup"]
        self.assertEqual(set(paths), {"tms", "tdi", "tdo", "tdo_rise", "tdo_fall", "enable", "release", "worst",
                                      "enable_Z0", "enable_Z1", "release_0Z", "release_1Z"})
        for check in ("setup", "hold"):
            for arc in timing.TDO_ARCS:
                self.assertGreater(results["fast"]["tap"][check][arc], 0)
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
