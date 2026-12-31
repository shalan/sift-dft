"""Exercise the synthesized design's RTL with an independent memory-port trace."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "sipath_sift/rtl/sift_march.v"
BENCH = ROOT / "tests/rtl"


def operations(depth, width, latency):
    """Expand the six March elements independently of the controller's FSM."""
    cycle = 0
    for descending, element in ((False, "0"), (False, "r1"), (False, "r0"),
                                (True, "r1"), (True, "r0"), (False, "r")):
        for address in (reversed(range(depth)) if descending else range(depth)):
            for op in element:
                yield cycle, address, int(op != "r"), (1 << width) - 1 if op == "1" else 0
                cycle += latency if op == "r" else 1
            if element == "r":  # the final compare occupies an edge without a write
                cycle += 1


class March(unittest.TestCase):
    @unittest.skipUnless(shutil.which("yosys"), "needs Yosys")
    def test_synthesis(self):
        subprocess.run(["yosys", "-q", "-p",
                        f'read_verilog "{RTL}"; synth -top sift_march; check -assert'], check=True, timeout=60)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_march(self):
        with tempfile.TemporaryDirectory() as d:
            sim = str(Path(d) / "sim")
            for n, w, latency, a in [(1, 1, 1, 0), (7, 8, 3, 6), (8, 32, 1, 0), (5, 5, 2, 2)]:
                subprocess.run(["iverilog", "-g2012", "-s", "march_tb", "-o", sim,
                                *[f"-Pmarch_tb.{key}={value}" for key, value in
                                  zip("NWLA", (n, w, latency, a))],
                                RTL, BENCH / "march_ram.v", BENCH / "march_tb.v"], check=True)
                ones = (1 << w) - 1
                for mode in range(8):
                    if n == 1 and mode == 3:
                        continue
                    with self.subTest(depth=n, width=w, latency=latency, fault=mode):
                        log = subprocess.check_output(["vvp", sim, f"+mode={mode}"], text=True, timeout=10)
                        trace, result = log.split("RESULT ")
                        ops = [tuple(map(int, row.split()[1:])) for row in trace.split("RESTART")[-1].splitlines()
                               if row.startswith("OP ")]
                        self.assertEqual(ops, list(operations(n, w, latency)))
                        cycles, failed, addr, want, got = result.splitlines()[0].split()
                        self.assertEqual(int(cycles), n * (6 + 5 * latency))
                        diagnosis = {1: (a, ones, str(ones - 1)), 2: (a, 0, "1"),
                                     3: (n - 1, 0, str(ones)), 4: (a, 0, "x"), 7: (a, 0, str(ones))}
                        self.assertEqual(int(failed), int(mode in diagnosis))
                        self.assertEqual((int(addr), int(want), got), diagnosis.get(mode, (0, 0, "0")))
