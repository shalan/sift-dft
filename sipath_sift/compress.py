"""Scan compression (``extensions.sift.compression``): a decompressor (broadcast, or an LFSR) and an XOR compactor.

The design is stitched into ``N`` short internal chains (``compression.chains``)
behind ``M`` scan-in and ``M`` scan-out pins (``chains.max``):

* decompressor, ``compression.decompressor``:

  - ``broadcast``: chain ``c`` is fed from scan-in pin ``c mod M`` through a
    buffer ``sift_cmp_bi_<c>`` (chains on one pin load the same bits);
  - ``lfsr``: an ``n``-bit Fibonacci LFSR (``sift_cmp_df_<i>``, a primitive
    polynomial from ``POLYS``) on the scan clock, every stage's D gated by scan
    enable (``sift_cmp_dg_<i>``: the register is 0 after any cycle with scan
    enable low, so each load starts from 0), scan-in pin ``p`` XORed into stage
    ``inject[p]`` (``sift_cmp_di_<p>``), and a phase shifter: chain ``c`` is
    fed the XOR of three stages (``sift_cmp_dp_<c>``). A load is ``w`` warm-up
    shifts longer than the longest chain, so that every cell's bit depends on
    the pins;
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
pin, for ``S`` cycles: the longest internal chain ``L``, plus the warm-up ``w``
with an LFSR. A chain ``n`` cells long gets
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

import random
import re

PREFIX = "sift_cmp_"
# primitive polynomials, Fibonacci feedback taps (Xilinx XAPP052): stage numbers 1..n XORed into stage 1
POLYS = {8: (8, 6, 5, 4), 12: (12, 6, 4, 1), 16: (16, 15, 13, 4), 20: (20, 17), 24: (24, 23, 22, 17),
         28: (28, 25), 32: (32, 22, 2, 1), 40: (40, 38, 21, 19), 48: (48, 47, 21, 20), 64: (64, 63, 61, 60)}


def lfsr_plan(n: int, m: int, chains: int, seed: int = 1) -> dict:
    """The LFSR decompressor for ``chains`` chains behind ``m`` scan-in pins: {"bits", "poly", "inject" (each
    pin's stage, 0-based), "taps" (each chain's three stages, distinct sets)}."""
    if n not in POLYS:
        raise ValueError(f"compression.lfsr_bits: {n}; known: {sorted(POLYS)}")
    if m > n:
        raise ValueError(f"compression.lfsr_bits: {n} stages for {m} scan pins: at least one stage per pin")
    if chains > n * (n - 1) * (n - 2) // 6:
        raise ValueError(f"compression.lfsr_bits: {n} stages give fewer than {chains} distinct phase-shifter taps")
    rnd, taps, seen = random.Random(seed), [], set()
    while len(taps) < chains:
        x = tuple(sorted(rnd.sample(range(n), 3)))
        if x not in seen:
            seen.add(x)
            taps.append(list(x))
    return {"bits": n, "poly": list(POLYS[n]), "inject": [round(p * n / m) for p in range(m)], "taps": taps}


def default_warmup(bits: int, m: int) -> int:
    """compression.warmup's default: lfsr_bits / (1.5 x scan pins), rounded up (E1 on picorv32: 24 bits, 2 pins: 8)."""
    return -(-2 * bits // (3 * m))


def lfsr_run(plan: dict, taps: list[list[int]], streams: list, S: int) -> list[list]:
    """What each chain is fed at each of ``S`` shifts, from 0 (cleared): ``[t][c]``. ``streams[p][t]``: what scan
    pin ``p`` drives at shift ``t``, as ints: 0/1 for values, or bit masks over variables for a symbolic run
    (the result then XORs them, as GF(2) linear forms). ``taps``: each chain's three stages, in chain order."""
    n, poly, inject = plan["bits"], plan["poly"], plan["inject"]
    s, out = [0] * n, []
    falling = plan.get("falling_heads", ())
    for t in range(S):
        out.append([s[a] ^ s[b] ^ s[c] for a, b, c in taps])
        fb = 0
        for e in poly:
            fb ^= s[e - 1]
        s = [fb] + s[:-1]
        for p, i in enumerate(inject):
            s[i] ^= streams[p][t]
        # The LFSR advances at the rising edge. Late heads see the new state on the same shift.
        for k in falling:
            a, b, c = taps[k]
            out[-1][k] = s[a] ^ s[b] ^ s[c]
    return out


def lfsr_of(rec: dict | None) -> dict | None:
    """The LFSR decompressor of sift.json's ``compress`` record, as ``view``/``streams`` take it (taps per chain,
    in the chains' order), or None (broadcast)."""
    lf = (rec or {}).get("lfsr")
    if not lf:
        return None
    return {"plan": lf, "taps": lf["chain_taps"], "warmup": int(lf["warmup"])}


def chain_feed(lfsr: dict | None, pins: list[int], loads: list[str], S: int) -> list[str]:
    """Per chain, the bits it is fed over a load (first shift first): its pin's stream (broadcast), or the LFSR's
    phase-shifter output. ``lfsr``: {"plan", "taps" (per chain)}."""
    if not lfsr:
        return [loads[p] for p in pins]
    run = lfsr_run(lfsr["plan"], lfsr["taps"], [[int(x) for x in s] for s in loads], S)
    return ["".join(str(run[t][c]) for t in range(S)) for c in range(len(pins))]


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
    between the decompressor and the chain heads, and inside the compactor): the test view, which zeroes the
    codec, cannot observe them; the chain test does. The walk goes through the codec's gates and the LFSR's stages
    (every load shifts through them), not the mask registers."""
    def through(inst, c):  # the codec's gates (decompressor, compactor, mask gates) and the LFSR's stages
        return is_codec(inst) and (not (c.is_flop or c.is_latch) or inst.startswith(PREFIX + "df_"))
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


def find_cells(lib, avoid=(), x_mask: bool = False, lfsr: bool = False) -> dict:
    """The library cells the codec uses: buf, xor, with ``x_mask`` andn (a & !b), mux and flop, with ``lfsr`` and
    (a & b), flop and xor3 (a ^ b ^ c, when the library has one: else two xors); each as Library.find gives it
    (cell, {name: pin}, out) or, for the flop, (cell, clock, data, q)."""
    need = {"buf": ("a", ["a"]), "xor": ("a^b", ["a", "b"])}
    if x_mask:
        need.update(andn=("a&!b", ["a", "b"]), mux=("(a&!s)|(b&s)", ["a", "b", "s"]))
    if lfsr:
        need.update(**{"and": ("a&b", ["a", "b"])})
    out, missing = {}, []
    for k, (fn, names) in need.items():
        out[k] = lib.find(fn, names, avoid)
        if out[k] is None:
            missing.append(fn)
    if lfsr:
        x3 = lib.find("a^b^c", ["a", "b", "c"], avoid)
        if x3 is not None:
            out["xor3"] = x3
    if x_mask or lfsr:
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
    out = {k: comb(k) for k in ("buf", "xor", "andn", "mux", "and", "xor3") if k in cells}
    if "flop" in cells:
        c, clk, d, q = cells["flop"]
        out["flop"] = {"master": c.name, "clk": clk, "d": d, "q": q}
    return out


def _xor_tree(level: list[str], name: str, add: list[str]) -> str:
    """A balanced tree of two-input XORs over ``level`` (wires ``<name>_<k>`` appended to ``add``); its expression.
    As in the hardware: one wide XOR is one gate whose truth table the fault grading's SAT miters spell out row by
    row (2^n rows: 40 chains on 2 pins wrote 1.8 GB per fault)."""
    w = 0
    while len(level) > 2:
        nxt = []
        for a in range(0, len(level) - 1, 2):
            x = f"{name}_{w}"
            w += 1
            add += [f"  wire {x};", f"  assign {x} = {level[a]} ^ {level[a + 1]};"]
            nxt.append(x)
        level = nxt + level[len(level) - len(level) % 2:]
    return " ^ ".join(level) if level else "1'b0"


def shifts(chains: list[dict], lfsr: dict | None = None) -> int:
    """Shift cycles per load: the longest chain, plus the LFSR's warm-up."""
    return max(ch["length"] for ch in chains) + (int(lfsr["warmup"]) if lfsr else 0)


def view(text: str, chains: list[dict], ff: list[str], pins: list[int], m: int, top: str = "sift_cut",
         lfsr: dict | None = None, pi_from: dict | None = None, fixed: dict | None = None) -> tuple[str, dict]:
    """The test view ``text`` (sipath_sift.cut) with the codec folded in: one input ``sift_ci_<p>_<t>`` per scan-in
    pin and shift, every ``sift_ppi_<k>`` a wire driven by what its cell is loaded with (the pin's input for the
    shift that loads it, or with ``lfsr`` the XOR of the inputs the LFSR's phase shifter combines for it), every
    ``sift_ppo_<k>`` a wire, and one output per scan-out pin and shift, the XOR of what it shows (inverted where the
    chains' links invert). ``ff``: the view's flip-flop order (CutMap.ff); ``pins``: each chain's scan pin (of
    ``m``); ``lfsr``: {"plan", "taps" (per chain), "warmup"}. Through JTAG (the decompressor fed from TDI, the
    boundary register too): ``pi_from`` {k: (pin, shift)}: primary input ``sift_pi_<k>`` is that scan-in bit (a
    wire, no input of its own); ``fixed`` {(pin, shift): 0/1}: scan-in bits a boundary cell of a held input pins
    down (constants, no input). Returns (text, {"L": shifts per load, "inputs", "outputs"})."""
    k_of = {inst: k for k, inst in enumerate(ff)}
    S = shifts(chains, lfsr)
    fixed = dict(fixed or {})
    pi_from = dict(pi_from or {})
    every = [f"sift_ci_{p}_{t}" for p in range(m) for t in range(S)]  # the symbolic run's variable numbering
    ins = [f"sift_ci_{p}_{t}" for p in range(m) for t in range(S) if (p, t) not in fixed]
    feed = None
    if lfsr:  # symbolic run: input p*S+t is bit p*S+t of each linear form
        feed = lfsr_run(lfsr["plan"], lfsr["taps"], [[1 << (p * S + t) for t in range(S)] for p in range(m)], S)
    drive, terms = {}, {}
    for c, (ch, p) in enumerate(zip(chains, pins)):
        par_in, par_out, _ = parities(ch)
        n = ch["length"]
        for j, inst in enumerate(ch["cells"]):
            k = k_of[inst]
            t = S - 1 - j  # the last shift lands in cell 0
            if feed is None:
                drive[k] = ([f"sift_ci_{p}_{t}"], par_in[j])
            else:
                e = feed[t][c]
                drive[k] = ([every[i] for i in range(len(every)) if e >> i & 1], par_in[j])
            terms.setdefault((p, n - 1 - j), []).append((k, par_out[j]))  # the last cell comes out first
    outs = [f"sift_co_{p}_{t}" for p in range(m) for t in range(S) if (p, t) in terms]
    m_hdr = re.search(r"module\s+" + re.escape(top) + r"\s*\((.*?)\);", text, re.S)
    if not m_hdr:
        raise ValueError(f"test view: no module {top}")
    end = text.find("endmodule", m_hdr.end())
    body = text[m_hdr.end():end]
    ports = [x.strip() for x in m_hdr.group(1).split(",") if x.strip()]
    tied = {f"sift_pi_{k}" for k in pi_from}
    ports = [x for x in ports if not x.startswith(("sift_ppi_", "sift_ppo_")) and x not in tied] + ins + outs
    body = re.sub(r"^(\s*)(?:input|output)(\s+sift_pp[io]_\d+\s*;)", r"\1wire\2", body, flags=re.M)
    for x in sorted(tied):
        body, n = re.subn(r"^(\s*)input(\s+" + x + r"\s*;)", r"\1wire\2", body, flags=re.M)
        if not n:
            raise ValueError(f"test view: no input {x}")
    add = [f"  input {x};" for x in ins] + [f"  output {x};" for x in outs]
    add += [f"  wire sift_ci_{p}_{t};\n  assign sift_ci_{p}_{t} = 1'b{int(v)};" for (p, t), v in sorted(fixed.items())]
    add += [f"  assign sift_pi_{k} = sift_ci_{p}_{t};" for k, (p, t) in sorted(pi_from.items())]
    for k in sorted(drive):
        src, inv = drive[k]
        expr = _xor_tree(src, f"sift_dx_{k}", add)
        add.append(f"  assign sift_ppi_{k} = {'~(' + expr + ')' if inv else expr};")
    for (p, t), ts in sorted(terms.items()):
        expr = _xor_tree([f"sift_ppo_{k}" for k, _ in ts], f"sift_cx_{p}_{t}", add)
        inv = sum(x for _, x in ts) & 1
        add.append(f"  assign sift_co_{p}_{t} = {'~(' + expr + ')' if inv else expr};")
    new = (text[:m_hdr.start()] + f"module {top} ({', '.join(ports)});" + body.rstrip() + "\n" + "\n".join(add)
           + "\n" + text[end:])
    return new, {"L": S, "inputs": ins, "outputs": outs}


def streams(chains: list[dict], pins: list[int], m: int, ins: list[str], outs: list[str], patterns: list[str],
            responses: list[str], lfsr: dict | None = None, fixed: dict | None = None) -> list[dict]:
    """Per pattern the pin streams, ``S`` shifts each (``shifts``): ``load`` (one string per scan-in pin) and
    ``unload`` (one per scan-out pin, the response of that pattern, shifted out while the next pattern loads;
    after the last, while zeros load), first character first. A chain ``n`` long shows its cells for the first
    ``n`` shifts, then what the next load feeds it (``chain_feed``); ``unload_end`` the same response as if zeros
    loaded next (the last pattern of a run that stops before the others). ``ins``/``outs``: the view's input and output
    order (``view``); ``fixed``: the view's constant scan-in bits {(pin, shift): 0/1} (its ``fixed``)."""
    S = shifts(chains, lfsr)
    pos_in = {x: k for k, x in enumerate(ins)}
    pos_out = {x: k for k, x in enumerate(outs)}
    fixed = dict(fixed or {})
    loads = [["".join(str(fixed[(p, t)]) if (p, t) in fixed else bits[pos_in[f"sift_ci_{p}_{t}"]]
                      for t in range(S)) for p in range(m)] for bits in patterns]
    tails = [(p, ch["length"], parities(ch)[2]) for ch, p in zip(chains, pins)]
    feeds = [chain_feed(lfsr, pins, ld, S) for ld in loads] + [["0" * S] * len(chains)]
    def unload(resp, nxt):
        unl = []
        for p in range(m):
            s = []
            for t in range(S):
                k = pos_out.get(f"sift_co_{p}_{t}")
                v = int(resp[k]) if k is not None else 0
                for c, (q, n, tot) in enumerate(tails):  # chains on this pin already showing the next load
                    if q == p and t >= n:
                        v ^= int(nxt[c][t - n]) ^ tot
                s.append(str(v))
            unl.append("".join(s))
        return unl
    return [{"load": loads[j], "unload": unload(resp, feeds[j + 1]), "unload_end": unload(resp, feeds[-1])}
            for j, resp in enumerate(responses)]


def tdi_bits(cells: list[dict], S: int) -> dict[str, int]:
    """Through the TAP (access: jtag|both) TDI feeds the decompressor and the boundary register alike: after a load
    of ``S`` shifts the boundary cell next to TDI (``cell`` 0) holds the last bit. {input bit: the shift whose
    scan-in bit its cell holds} for the input cells (sipath_sift.jtag.plan's ``cells``)."""
    if len(cells) > S:
        raise ValueError(f"scan compression through JTAG: {len(cells)} boundary cells but loads of {S} shifts")
    return {c["bit"]: S - 1 - int(c["cell"]) for c in cells if c["dir"] == "input"}


def fixed_of(rec: dict | None) -> dict:
    """The constant scan-in bits of patterns.json's ``compress`` record: {(pin, shift): 0/1}."""
    return {(int(p), int(t)): int(v) for p, t, v in (rec or {}).get("fixed") or []}


def mask_stream(L: int) -> str:
    """The mask pin's stream: every chain in its compactor (SiFT's patterns have no unknown responses)."""
    return "0" * L
