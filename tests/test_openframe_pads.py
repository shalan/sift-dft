"""Optional fault injection on the actual frame, after a clean assembled replay."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from sipath.tools.openroad.session import NativeRunner
from sipath_sift import chip


def faults(text):
    # Only the IO frame changes. Leave pad numbering and powered wrapper untouched.
    def change(old, new):
        if text.count(old) != 1:
            raise ValueError(f"expected one connection {old}")
        return text.replace(old, new)

    tms, tdi = ".IN(gpio_in[10])", ".IN(gpio_in[11])"
    return {"swap": change(tms, ".IN(swap_pad)").replace(tdi, tms).replace(".IN(swap_pad)", tdi),
            "disconnect": change(".IN(gpio_in[9])", ".IN()"),
            "enable": change(".OE_N(gpio_oeb[13])", ".OE_N(~gpio_oeb[13])")}


@unittest.skipUnless(os.environ.get("SIFT_CHIP_RUN"), "set SIFT_CHIP_RUN for the routed OpenFrame regression")
class OpenFrame(unittest.TestCase):
    def test_real_frame(self):
        from sipath.assembly import load
        from sipath.fingerprint import file_hash
        run = Path(os.environ["SIFT_CHIP_RUN"]).resolve()
        manifest = run / "integrate/0/chip_assembly.json"
        files = json.loads(manifest.read_text())["files"]
        data = load(manifest, files["chip_gds"]["path"], files["wrapper_gds"]["path"])
        clean = json.loads((run / "sift_chip_replay/0/sift_chip_replay.json").read_text())
        self.assertEqual(clean["status"], "passed")
        self.assertEqual(clean["assembly"], data["identity"])
        wrapper = json.loads((run / "sift_replay/0/sift_replay.json").read_text())["jtag_scan"]
        self.assertEqual(wrapper["failed"], 0)
        self.assertEqual(clean["svf"], file_hash(wrapper["svf"]))
        shifts = chip.vectors(Path(wrapper["svf"]).read_text(), wrapper["of"], wrapper["tck_ns"])
        original = Path(files["frame_io"]["path"]).read_text()
        for label, source in faults(original).items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as wd:
                context = SimpleNamespace(dir=wd, path=lambda name: str(Path(wd) / name),
                                          runner=NativeRunner("openroad"))
                copy = Path(wd) / "broken.v"
                copy.write_text(source)
                inputs = {"files": {**files, "frame_io": {"path": str(copy)}}}
                result = chip.simulate(context, inputs, shifts, wrapper["tck_ns"], [])
                self.assertEqual(result["status"], "failed", result)
                self.assertIn("gpio[13]", result["first_failure"]["check"])
