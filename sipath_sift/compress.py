"""Scan compression (``extensions.sift.compression``): broadcast scan-ins and an XOR compactor.

The design is stitched into ``N`` short internal chains (``compression.chains``)
behind ``M`` scan-in and ``M`` scan-out pins (``chains.max``):

* decompressor: chain ``c`` is fed from scan-in pin ``c mod M`` through a
  buffer ``sift_cmp_bi_<c>`` (broadcast: chains on one pin load the same bits);
* compactor: chain ``c``'s scan-out goes to scan-out pin ``c mod M`` through a
  balanced tree of XOR gates (``sift_cmp_x_<pin>_<k>``; a buffer
  ``sift_cmp_bo_<pin>`` for a pin with one chain);
* X-masking (``compression.x_mask``): a mask bit per chain takes the chain out
  of its tree (``sift_cmp_mk_<c>``: scan-out AND NOT mask). The bits shift in
  through ``pins.mask`` with each pattern (``sift_cmp_mr_<c>``, a shift register
  on the scan clock) and move to a hold register (``sift_cmp_ms_<c>``, with its
  mux ``sift_cmp_mm_<c>``) on the capture pulse, so they stay put while that
  pattern's response is unloaded.

Every shift cycle loads one bit per scan-in pin and unloads one bit per scan-out
pin, for ``L`` cycles: the longest internal chain. A chain ``n`` cells long gets
the last ``n`` bits of its pin's stream; at shift cycle ``t`` its scan-out shows
its cell ``n-1-t`` (``t < n``), then the bits of the next load that have passed
through it.

The analyses see the chains as without compression: the codec view (the access
view, ``sipath_sift.access``) cuts each chain's first scan-in pins and last
scan-out pin to ports ``sift_cmp_si_<c>`` / ``sift_cmp_so_<c>``. ATPG and fault
grading run on the test view with the codec folded in (``view``): one input per
scan-in pin and shift cycle (``sift_ci_<pin>_<t>``) drives the pseudo-inputs of
every cell it loads, and one output per scan-out pin and shift cycle
(``sift_co_<pin>_<t>``) is the XOR of the pseudo-outputs it shows. The patterns
are then the pin streams themselves (``streams``).
"""
from __future__ import annotations

import re

PREFIX = "sift_cmp_"


def is_codec(name: str) -> bool:
    return name.startswith(PREFIX)


def chain_ports(n: int) -> tuple[list[str], list[str]]:
    """The internal chains' ports in the codec view (and the temporary ports execute_dft_plan stitches to)."""
    return [f"{PREFIX}si_{c}" for c in range(n)], [f"{PREFIX}so_{c}" for c in range(n)]


def parities(ch: dict) -> tuple[list[int], list[int], int]:
    """Inversion parity from the scan-in to each cell, from each cell to the scan-out, and through the chain."""
    inv = set(ch["inverted"])  # link j feeds cell j; link length feeds the scan-out
    acc, pin = 0, []
    for j in range(ch["length"]):
        acc ^= j in inv
        pin.append(acc)
    total = acc ^ (ch["length"] in inv)
    return pin, [total ^ pin[j] for j in range(ch["length"])], total


def pin_side(g, scan_in: list[str], scan_out: list[str]) -> set[str]:
    """The buffers and inverters on the codec's shift paths (repair's, on the scan-in, mask and scan-out nets,
    between the broadcast buffers and the chain heads, and inside the compactor): the test view, which zeroes the
    codec, cannot observe them; the chain test does. The walk goes through the codec's gates, not its flops."""
    def through(inst, c):  # the codec's gates (broadcast buffers, compactor, mask gates), not its registers
        return is_codec(inst) and not (c.is_flop or c.is_latch)
    out: set[str] = set()
    todo = [g.net(p) for p in scan_in]
    seen: set[str] = set()
    while todo:  # forward from the scan-in and mask pins to the codec
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        for ld in g.loads.get(n) or []:
            c = g.cell(ld.inst) if ld.inst else None
            if c is not None and (through(ld.inst, c) or (c.is_buffer or c.is_inverter)):
                if not is_codec(ld.inst):
                    out.add(ld.inst)
                todo += [g.pin_net(ld.inst, o) for o in c.outputs if g.pin_net(ld.inst, o)]
    todo = [g.net(p) for p in scan_out]
    while todo:  # back from the scan-out pins to the compactor
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        for d in g.drivers.get(n) or []:
            c = g.cell(d.inst) if d.inst else None
            if c is not None and (through(d.inst, c) or (c.is_buffer or c.is_inverter)):
                if not is_codec(d.inst):
                    out.add(d.inst)
                todo += [g.pin_net(d.inst, i) for i in c.inputs if g.pin_net(d.inst, i)]
    return out


def find_cells(lib, avoid=(), x_mask: bool = False) -> dict:
    """The library cells the codec uses: buf, xor, and with ``x_mask`` andn (a & !b), mux and flop; each as
    Library.find gives it (cell, {name: pin}, out) or, for the flop, (cell, clock, data, q)."""
    need = {"buf": ("a", ["a"]), "xor": ("a^b", ["a", "b"])}
    if x_mask:
        need.update(andn=("a&!b", ["a", "b"]), mux=("(a&!s)|(b&s)", ["a", "b", "s"]))
    out, missing = {}, []
    for k, (fn, names) in need.items():
        out[k] = lib.find(fn, names, avoid)
        if out[k] is None:
            missing.append(fn)
    if x_mask:
        out["flop"] = lib.flop(avoid)
        if out["flop"] is None:
            missing.append("a plain D flip-flop")
    if missing:
        raise RuntimeError(f"scan compression: the library has no cell for {', '.join(missing)}")
    return out


def tcl_cells(cells: dict) -> dict:
    """``find_cells``' result as plain names for ops.insert_codec."""
    def comb(k):
        c, pins, o = cells[k]
        return {"master": c.name, **pins, "x": o}
    out = {k: comb(k) for k in ("buf", "xor", "andn", "mux") if k in cells}
    if "flop" in cells:
        c, clk, d, q = cells["flop"]
        out["flop"] = {"master": c.name, "clk": clk, "d": d, "q": q}
    return out


def view(text: str, chains: list[dict], ff: list[str], pins: list[int], m: int, top: str = "sift_cut"
         ) -> tuple[str, dict]:
    """The test view ``text`` (sipath_sift.cut) with the codec folded in: every ``sift_ppi_<k>`` a wire driven by
    its scan-in pin's input for the shift cycle that loads it, every ``sift_ppo_<k>`` a wire, and one output per
    scan-out pin and shift cycle, the XOR of what it shows (inverted where the chains' links invert). ``ff``: the
    view's flip-flop order (CutMap.ff); ``pins``: each chain's scan pin (of ``m``). Returns (text, {"L", "inputs", "outputs"})."""
    k_of = {inst: k for k, inst in enumerate(ff)}
    L = max(ch["length"] for ch in chains)
    drive, terms = {}, {}
    for ch, p in zip(chains, pins):
        par_in, par_out, _ = parities(ch)
        n = ch["length"]
        for j, inst in enumerate(ch["cells"]):
            k = k_of[inst]
            drive[k] = (f"sift_ci_{p}_{L - 1 - j}", par_in[j])  # the last shift lands in cell 0
            terms.setdefault((p, n - 1 - j), []).append((k, par_out[j]))  # the last cell comes out first
    ins = [f"sift_ci_{p}_{t}" for p in range(m) for t in range(L)]
    outs = [f"sift_co_{p}_{t}" for p in range(m) for t in range(L) if (p, t) in terms]
    m_hdr = re.search(r"module\s+" + re.escape(top) + r"\s*\((.*?)\);", text, re.S)
    if not m_hdr:
        raise ValueError(f"test view: no module {top}")
    end = text.find("endmodule", m_hdr.end())
    body = text[m_hdr.end():end]
    ports = [x.strip() for x in m_hdr.group(1).split(",") if x.strip()]
    ports = [x for x in ports if not x.startswith(("sift_ppi_", "sift_ppo_"))] + ins + outs
    body = re.sub(r"^(\s*)(?:input|output)(\s+sift_pp[io]_\d+\s*;)", r"\1wire\2", body, flags=re.M)
    add = [f"  input {x};" for x in ins] + [f"  output {x};" for x in outs]
    for k in sorted(drive):
        src, inv = drive[k]
        add.append(f"  assign sift_ppi_{k} = {'~' if inv else ''}{src};")
    for (p, t), ts in sorted(terms.items()):
        # a balanced tree of two-input XORs, as in the hardware: one wide XOR is one gate whose truth table the
        # fault grading's SAT miters spell out row by row (2^n rows: 40 chains on 2 pins wrote 1.8 GB per fault)
        level, w = [f"sift_ppo_{k}" for k, _ in ts], 0
        while len(level) > 2:
            nxt = []
            for a in range(0, len(level) - 1, 2):
                x = f"sift_cx_{p}_{t}_{w}"
                w += 1
                add += [f"  wire {x};", f"  assign {x} = {level[a]} ^ {level[a + 1]};"]
                nxt.append(x)
            level = nxt + level[len(level) - len(level) % 2:]
        expr = " ^ ".join(level)
        inv = sum(x for _, x in ts) & 1
        add.append(f"  assign sift_co_{p}_{t} = {'~(' + expr + ')' if inv else expr};")
    new = (text[:m_hdr.start()] + f"module {top} ({', '.join(ports)});" + body.rstrip() + "\n" + "\n".join(add)
           + "\n" + text[end:])
    return new, {"L": L, "inputs": ins, "outputs": outs}


def streams(chains: list[dict], pins: list[int], m: int, ins: list[str], outs: list[str], patterns: list[str],
            responses: list[str]) -> list[dict]:
    """Per pattern the pin streams: ``load`` (one string per scan-in pin) and ``unload`` (one per scan-out pin, the
    response of that pattern, shifted out while the next pattern loads; after the last, while zeros load), first
    character first. ``ins``/``outs``: the view's input and output order (``view``)."""
    L = max(ch["length"] for ch in chains)
    pos_in = {x: k for k, x in enumerate(ins)}
    pos_out = {x: k for k, x in enumerate(outs)}
    loads = [["".join(bits[pos_in[f"sift_ci_{p}_{t}"]] for t in range(L)) for p in range(m)] for bits in patterns]
    tails = [(p, ch["length"], parities(ch)[2]) for ch, p in zip(chains, pins)]
    out = []
    for j, resp in enumerate(responses):
        nxt = loads[j + 1] if j + 1 < len(loads) else ["0" * L] * m
        unl = []
        for p in range(m):
            s = []
            for t in range(L):
                k = pos_out.get(f"sift_co_{p}_{t}")
                v = int(resp[k]) if k is not None else 0
                for q, n, tot in tails:  # chains on this pin already showing the next load
                    if q == p and t >= n:
                        v ^= int(nxt[q][t - n]) ^ tot
                s.append(str(v))
            unl.append("".join(s))
        out.append({"load": loads[j], "unload": unl})
    return out


def mask_stream(L: int) -> str:
    """The mask pin's stream: every chain in its compactor (SiFT's patterns have no unknown responses)."""
    return "0" * L
