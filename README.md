# SiFT — design-for-test for sipath

**SiFT** (*Silicon Fault Test*) is a [sipath](https://github.com/shalan/sipath)
plugin that adds design for test to sipath's RTL-to-GDS flow. It inserts scan
and boundary scan, makes the test patterns from the signed-off netlist, and
proves before tape-out that the chains, the patterns and the TAP work on the
routed layout.

It is a separate package (distribution `sipath-sift`) that depends on sipath;
sipath does not depend on it. It brings its own tools image.

- **[Tutorial](docs/tutorial.md)**: step by step from one scan chain to
  at-speed test through JTAG and scan compression, on sipath's gcd8.
- **[Walk-through](docs/walkthrough.html)**: an illustrated page to open in a
  browser. Step a pattern through a scan chain and the TAP, then follow an
  OpenFrame chip and picorv32 through the choices a tape-out needs.
- **[User guide](docs/sift.md)**: setup, configuration, JTAG and OpenFrame,
  outputs, troubleshooting and limits.
- **[SRAM self-test](docs/mbist.md)** covers opt-in destructive March C−
  over JTAG, failure diagnostics and a runnable single-port example.
- **[Reference](docs/reference.md)**: every `extensions.sift` key, step
  parameter, check, score and template, generated from the code.
- **[Status](STATUS.md)**: milestones and what was found while building them.

## Features

**Scan insertion**

- DFT design-rule checks on the synthesized netlist, with test-mode fixes that
  `sift_equiv` later proves transparent: internal resets, clock gates, clocks
  made by logic, latches and macro outputs
  ([design rules](docs/sift.md#design-rules-and-test-mode-fixes)).
- Flip-flops replaced by scan flip-flops and stitched after placement, so the
  chain order follows the layout.
- Several balanced chains, one or more per clock domain, or chains that cross
  domains with lockup latches ([chains](docs/sift.md#chains)).
- The chain count chosen from a test-time target, or by scoring variants.
- Instances kept out of the chains, held inputs and masked outputs
  ([test constraints](docs/sift.md#test-constraints)).

**Test access**

- Direct scan pins (`scan_en`, `scan_in_<k>`, `scan_out_<k>`).
- IEEE 1149.1 boundary scan and a TAP: EXTEST, SAMPLE/PRELOAD, IDCODE, INTEST
  and BYPASS, with a BSDL file ([boundary scan](docs/sift.md#boundary-scan-and-the-tap)).
- The chains through the TAP (instruction SCAN), next to the scan pins or
  instead of them: JTAG-only access needs no test pins at all, and the TAP can
  sit on pads the design leaves unused
  ([chains through JTAG](docs/sift.md#the-chains-through-jtag)).
- A ChipFoundry OpenFrame template that passes signoff and the frame's
  precheck ([OpenFrame](docs/sift.md#an-openframe-chip)).

**Test patterns**

- Stuck-at ATPG with Quaigh on the signed-off netlist.
- SiFT's own fault grading: every stuck-at fault on every cell pin, each one
  missed given a class and a reason, test and fault coverage
  ([fault classes](docs/sift.md#fault-classes)).
- Compaction to the patterns needed for the same faults (picorv32: 1,148
  instead of 3,121) ([compaction](docs/sift.md#compaction)).
- Transition faults by launch-on-capture, with random patterns and a SAT
  solver ([transition faults](docs/sift.md#transition-faults)).
- On-chip clock control for at-speed capture from the functional clock while
  the tester shifts slowly, through scan pins or through the TAP (instruction
  SCAN_AS) ([on-chip clock control](docs/sift.md#on-chip-clock-control)).

**Scan compression**

- Many short internal chains behind a few scan pins: an LFSR decompressor with
  a phase shifter (or broadcast scan-ins), an XOR compactor and optional
  per-chain X-masking ([scan compression](docs/sift.md#scan-compression)).
- ATPG through the codec, a SAT top-up for the faults Quaigh misses, and every
  fault lost to compression counted against coverage. On picorv32: 11.3× less
  test data and 31× less test time, with no coverage lost.
- Together with transition faults, on-chip clock control, a test-time target
  and JTAG access (TDI feeds the decompressor, the compactor TDO). On picorv32
  with transition faults: 99.82 % against 99.99 % without compression
  ([with SiFT's other features](docs/sift.md#with-sifts-other-features)).

**Verification and signoff**

- Three required signoff checks: the chains trace as stitched (`sift_chain`),
  the design is unchanged in functional mode (`sift_equiv`), and test mode
  meets timing at every corner (`sift_timing`)
  ([signoff checks](docs/sift.md#signoff-checks)).
- Every pattern replayed on the routed gate-level netlist (Verilator, and a
  sample on Icarus), and through the TAP pins with JTAG.
- A JTAG self-test of the TAP and the boundary cells, and a pulse test of the
  clock control, on the routed netlist with the PDK's cell models.
- Coverage minimums and every replay in sipath's own verdict and exit status,
  and a DFT section in sipath's run report.

**Outputs**

- STIL (IEEE 1450), a self-checking Verilog testbench, SVF and BSDL.
- A DFT report with one verdict line, `sift.json`, `sift_*` metrics, and
  scores for choosing among variants ([outputs](docs/sift.md#outputs)).

## Quick start

```bash
git clone https://github.com/shalan/sipath && python3 -m pip install -e sipath ciel
```

```bash
git clone https://github.com/shalan/sift-dft && python3 -m pip install -e sift-dft
```

```bash
cd sift-dft && docker build -t sipath-sift-tools:0.1.0 docker   # sipath's locked image + Quaigh
```

```bash
python3 -m sipath run examples/gcd8_sift.yaml runs/gcd8_sift -v
```

See sipath's README for its PDK and tools setup (`python3 -m sipath install-pdk`).

A design file loads the plugin, configures it under `extensions.sift`, and
places SiFT's steps in its flow (see [the guide](docs/sift.md#add-sift-to-a-design)):

```yaml
plugins: [sipath_sift]
extensions:
  sift:
    chains: {max: 4, test_time_ms: 0.5}
    exclude: [u_sync_*]
    constraints: {hold: {mode_sel: 0}, mask_outputs: [dbg_*]}
```

For a ChipFoundry OpenFrame chip with JTAG on five GPIO pads and no other test
pins:

```bash
python3 -m sipath new my_chip --template openframe_sift --set inputs=4 --set outputs=4
```

## Steps and checks

| step | after | kind | does |
|---|---|---|---|
| `sift_prep` | `synth` | tool | DFT design rules and test-mode fixes; scan ports; boundary scan and the TAP; the pattern estimate for a test-time target; `sift.json` |
| `sift_scan` | `floorplan` | OpenROAD | `scan_replace`; excluded and `dont_touch` instances keep their flip-flops |
| `sift_stitch` | `place` | OpenROAD | chains stitched and balanced, lockup latches between clocks, the JTAG hookup; chains traced and recorded |
| `sift_atpg` | `signoff` | tool | stuck-at ATPG with Quaigh on the signed-off netlist |
| `sift_replay` | `sift_atpg` | tool | STIL, testbench and SVF; every pattern replayed on the routed netlist (Verilator, a sample on Icarus); the JTAG self-test; the DFT report and verdict |

Signoff checks, all required: `sift_chain`, `sift_equiv` and `sift_timing`.

Scores:

- `sift_done`, the default for SiFT's tool steps;
- `sift_shortest_chains`;
- `sift_best_coverage`;
- `sift_least_test_time`.

Every attempt records `sift_*` metrics.

## State

Milestones M0 (foundation) to M3 (pattern quality and at-speed) are done, and
M4's goal, scan compression with 10× less test data and at most 0.5 pp of
coverage lost on picorv32, is met, and compression works together with JTAG
access, clock control, transition faults and a test-time target.
M5 includes single-port SRAM MBIST. Diagnosis, test points and IEEE
1500/1687 remain on the [roadmap](STATUS.md).

It is tested on sky130 hd only. See [limits](docs/sift.md#limits).

## Tests

```bash
python3 -m unittest discover tests                   # no tools, a few seconds
```

```bash
python3 -m sipath_sift docs                          # regenerate docs/reference.md
```

A unit test fails when `docs/reference.md` is out of date.

## License

Apache-2.0, as sipath. `examples/rtl/picorv32.v` is PicoRV32 (ISC, with its
header kept); the gcd8 example uses sipath's own RTL. SiFT's TAP and boundary
cells (`sipath_sift/rtl/sift_jtag.v`) are written from the standard.
