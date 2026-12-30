"""Index an extraction provider's assembly-specific timing release for SiFT."""
from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path

from sipath.fingerprint import file_hash

SCHEMA = "sift.openframe.timing.v1"
IO_KEYS = {"input_min_ns", "input_max_ns", "output_min_ns", "output_max_ns",
           "input_transition_ns", "load_pf", "uncertainty_ns"}


def constraints(raw):
    if set(raw) != IO_KEYS:
        raise ValueError(f"expected tester assumptions {sorted(IO_KEYS)}")
    io = {}
    for name, value in raw.items():
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError(f"expected a finite number for {name}")
        io[name] = float(value)
    if (io["input_min_ns"] > io["input_max_ns"] or io["output_min_ns"] > io["output_max_ns"]
            or min(io["input_transition_ns"], io["load_pf"]) <= 0 or io["uncertainty_ns"] < 0):
        raise ValueError("invalid I/O timing window, transition, load or uncertainty")
    return io


def check_identity(data, release):
    if (release.get("assembly") != data["identity"]
            or release.get("chip_gds") != data["files"]["chip_gds"]["digest"]):
        raise ValueError("timing release does not match this assembly and chip GDS")
    if not re.fullmatch(r"user_project/sift_jtag_\d+/[AB]", release["gate_enable"]):
        raise ValueError("expected the SCAN clock gate's enable pin")
    constraints(release["io"])


def record(path):
    path = Path(path).resolve()
    if (not path.is_file() or not path.stat().st_size or re.search(r"[{}\\\r\n]", str(path))):
        raise ValueError(f"invalid timing input {path}")
    return {"path": str(path), "digest": file_hash(str(path))}


def index(data, root):
    """Hash the supplied inputs. The provider must already identify the extracted layout."""
    root = Path(root)
    release = json.loads((root / "tester.json").read_text())
    check_identity(data, release)
    corners = {}
    for name, wrapper in data["wrapper_corners"].items():
        directory = root / name
        libs = [record(p) for p in sorted(directory.glob("*.lib"))]
        if not libs:
            raise ValueError(f"missing frame Liberty for {name}")
        corners[name] = {"frame_liberty": libs, "spef": record(directory / "chip.spef"),
                         "standard_cell": wrapper["liberty"]["digest"]}
    return {"schema": SCHEMA, "release": release, "corners": corners}


def load(data, path, expected, evidence):
    """Revalidate every required corner before starting any analysis."""
    manifest = record(path)
    if manifest["digest"] != expected:
        raise ValueError("chip timing index changed or its digest was omitted")
    evidence.append(manifest["path"])
    views = json.loads(Path(path).read_text())
    if views["schema"] != SCHEMA or not views["corners"] or set(views["corners"]) != set(data["wrapper_corners"]):
        raise ValueError("missing or incorrect timing corners")
    check_identity(data, views["release"])
    wrapper_spefs = {v["spef"]["digest"] for v in data["wrapper_corners"].values()}
    for name, view in views["corners"].items():
        reference = data["wrapper_corners"][name]
        if (not view["frame_liberty"] or view["standard_cell"] != reference["liberty"]["digest"]
                or view["spef"]["digest"] in wrapper_spefs):
            raise ValueError(f"wrong timing scope or models at {name}")
        for item in [*view["frame_liberty"], view["spef"]]:
            if record(item["path"]) != item:
                raise ValueError(f"changed {name} timing input {item['path']}")
            evidence.append(item["path"])
        with open(view["spef"]["path"], encoding="utf-8") as fh:
            header = fh.read(16384)
        if not re.search(r'^\*DESIGN\s+"caravel_openframe"\s*$', header, re.M):
            raise ValueError(f"{name} needs whole-chip SPEF for caravel_openframe")
    return views


def main():
    from sipath.assembly import load as assembly
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assembly", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    files = json.loads(args.assembly.read_text())["files"]
    data = assembly(args.assembly, files["chip_gds"]["path"], files["wrapper_gds"]["path"])
    path = args.directory.resolve() / "chip_timing.json"
    views = index(data, args.directory)
    path.write_text(json.dumps(views, indent=2, sort_keys=True) + "\n")
    checksum = file_hash(str(path))
    load(data, path, checksum, [])
    print("- step: sift_chip_timing")
    print("  variants: " + json.dumps([{"views": str(path), "digest": checksum}]))


if __name__ == "__main__":
    main()
