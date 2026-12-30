"""Single-port SRAM binding. Only the temporary synthesis stub has the extra pins."""
from pathlib import Path

from sipath.netlist import Port

from . import drc
from .netgraph import Graph

IR = "0110"
RTL = Path(__file__).parent / "rtl"


def validate(spec):
    for key in ("instance", "master", "clock", "enable_pin", "write_pin", "address", "write_data", "read_data"):
        if not isinstance(spec.get(key), str) or not spec[key].strip():
            raise ValueError(f"mbist needs {key}")
    for key in ("depth", "width", "read_latency"):
        if type(spec.get(key)) is not int or spec[key] < 1:
            raise ValueError(f"mbist.{key} must be a positive integer")
    if cycles(spec) >= 2**32:
        raise ValueError("mbist cycle count overflows the status register")
    mask = spec.get("mask_bits", 0)
    if (type(mask) is not int or mask < 0 or bool(mask) != bool(spec.get("mask"))
            or (mask and spec["width"] % mask)):
        raise ValueError("mbist.mask and mask_bits must specify equal-sized write lanes")


def cycles(spec):
    return spec["depth"] * (6 + 5 * spec["read_latency"])


def address_bits(spec):
    return max(1, (spec["depth"] - 1).bit_length())


def bind(mod, lib, spec, clocks):
    """Validate all pins before moving any. Return temporary core ports and RTL for the TAP wrapper."""
    validate(spec)
    g = Graph(mod, lib)
    inst = g.insts.get(spec["instance"])
    if not inst or inst.cell != spec["master"] or not lib.get(inst.cell) or not drc.is_macro(lib.get(inst.cell)):
        raise ValueError(f"mbist needs a matching hard macro and Liberty view for {spec['instance']}")
    aw, width = address_bits(spec), spec["width"]
    sizes = {"clock": 1, "enable_pin": 1, "write_pin": 1, "address": aw,
             "write_data": width, "read_data": width}
    if spec.get("mask"):
        sizes["mask"] = spec["mask_bits"]
    if any(type(spec.get(k, False)) is not bool for k in ("mask_low", "write_low", "enable_low")):
        raise ValueError("mbist control polarities must be boolean")
    if len({spec[k] for k in sizes}) != len(sizes):
        raise ValueError("mbist pin roles must be distinct")
    if any(n.startswith("sift_mb_") for n in [*mod.port_bits(), *mod.wires, *g.insts]):
        raise ValueError("mbist reserved prefix sift_mb_ already in use")
    mapping = {}
    for role, size in sizes.items():
        pin = spec[role]
        want = "output" if role == "read_data" else "input"
        if lib[inst.cell].pins.get(pin, {}).get("direction") != want:
            raise ValueError(f"mbist {role} needs a Liberty {want} pin {pin}")
        bits = [pin] if size == 1 and pin in inst.conns else [f"{pin}[{i}]" for i in range(size)]
        if {p for p in inst.conns if p.split("[")[0] == pin} != set(bits):
            raise ValueError(f"mbist {role}: expected {size} connected bits on {pin}")
        mapping[role] = bits
    if inst.conns.get(spec["clock"]) not in clocks:
        raise ValueError("mbist needs a synchronous port clocked directly by a design clock")
    extra = {pin for pin, net in inst.conns.items() if pin.split("[")[0] not in {spec[k] for k in sizes}
             and net not in ("1'b0", "1'b1")}
    if extra:
        raise ValueError(f"mbist unsupported extra macro connections: {sorted(extra)}")

    ports, wires = [], []

    def bridge(role, direction):
        names = []
        for i, bit in enumerate(mapping[role]):
            name = f"sift_mb_{direction}_{role}_{i}"
            ports.append(Port(name, direction))
            wires.append(f"  wire {name};")
            if direction == "output":
                mod.assigns.append((name, inst.conns[bit]))
            else:
                inst.conns[bit] = name
            names.append(name)
        return "{" + ", ".join(reversed(names)) + "}"

    # Preserve every functional connection, including per-lane write controls.
    old = {key: bridge(key, "output") for key in mapping}
    new = {key: bridge(key, "input") for key in mapping if key != "read_data"}
    low_en, low_wr = int(spec.get("enable_low", False)), int(spec.get("write_low", False))
    mux = {"clock": "sift_mb_tck", "address": "mb_addr", "write_data": "mb_din",
           "enable_pin": f"mb_en ^ 1'b{low_en}", "write_pin": f"mb_wr ^ 1'b{low_wr}"}
    if spec.get("mask"):
        mux["mask"] = f"{sizes['mask']}'b" + ("0" if spec.get("mask_low") else "1") * sizes["mask"]
    wires += ["  wire mb_sel, mb_capture, mb_shift, mb_update, mb_tdo, mb_en, mb_wr;",
              "  wire sift_mb_tck, sift_mb_trst_n, sift_mb_tdi;",
              f"  wire [{aw-1}:0] mb_addr;", f"  wire [{width-1}:0] mb_din;",
              f"  sift_mbist_dr #(.DEPTH({spec['depth']}), .WIDTH({width}), .READ_LATENCY({spec['read_latency']}))",
              "    sift_mb_dr (.tck(sift_mb_tck), .trst_n(sift_mb_trst_n), .selected(mb_sel),",
              "      .capture(mb_capture), .shift(mb_shift), .update(mb_update), .tdi(sift_mb_tdi),",
              "      .tdo(mb_tdo), .en(mb_en), .wr(mb_wr), .addr(mb_addr), .din(mb_din),",
              f"      .dout(mb_sel ? {old['read_data']} : {width}'b0));"]
    for key, signal in mux.items():
        normal = old[key]
        if key in ("enable_pin", "write_pin"):
            inactive = low_en if key == "enable_pin" else low_wr
            normal = f"sift_scan_sel ? 1'b{inactive} : {normal}"
        wires.append(f"  assign {new[key]} = mb_sel ? {signal} : {normal};")
    mod.ports.extend(ports)
    return ports, wires
