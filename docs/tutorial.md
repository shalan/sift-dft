# SiFT tutorial

This tutorial takes one small design, sipath's 8-bit GCD (`gcd8`, 28
flip-flops), from no test logic to a scan design that is tested at speed
through five JTAG pins, and then to scan compression. Each step changes a few
lines of the design file and runs the whole flow again. You will learn what
each part of SiFT adds and where to look at the result.

| step | you add | you get |
|---|---|---|
| [1](#step-1-one-scan-chain) | SiFT and one scan chain | stuck-at patterns, replayed on the routed netlist |
| [2](#step-2-read-the-results) | nothing | a tour of the report, the patterns and the files for a tester |
| [3](#step-3-more-chains-a-test-time-target-and-a-coverage-minimum) | more chains, a test-time target and a coverage minimum | a shorter test that the run's verdict checks |
| [4](#step-4-at-speed-test-with-on-chip-clock-control) | transition faults and on-chip clock control | at-speed patterns with the clock pulses made on the chip |
| [5](#step-5-everything-through-jtag) | boundary scan and a TAP, and no test pins | the same tests through five JTAG pins, as SVF |
| [6](#step-6-scan-compression) | scan compression | the stuck-at test with fewer bits on one scan pin |

Each run of gcd8 takes two to five minutes. For the picture of how a scan
test works and how a real chip is set up for tape-out, open the illustrated
[walk-through](walkthrough.html) in a browser. The [user guide](sift.md) explains
every feature in full and the [reference](reference.md) lists every key.

## Before you start

You need sipath with its PDK and tools working. If you have not run sipath
before, follow its README first and check that its own example runs. Then
install SiFT and build its tools image, which is sipath's locked image plus
Quaigh, the ATPG engine:

```bash
git clone https://github.com/shalan/sift-dft && python3 -m pip install -e sift-dft
```

```bash
docker build -t sipath-sift-tools:0.1.0 sift-dft/docker
```

Make a folder for the tutorial with gcd8's RTL and SDC, which come with SiFT's
examples:

```bash
mkdir -p sift-tutorial/rtl && cp sift-dft/examples/rtl/gcd8.v sift-dft/examples/rtl/gcd8.sdc sift-tutorial/rtl/
```

```bash
cd sift-tutorial
```

All commands below run in `sift-tutorial`.

## Step 1: one scan chain

Write `design.yaml`:

```yaml
name: gcd8
top: gcd8
mode: macro
pdk: sky130A
rtl: [rtl/gcd8.v]
sdc: rtl/gcd8.sdc
core_utilization: 0.35
core_margin: 6.0
is_core: false
plugins: [sipath_sift]
extensions:
  sift:
    chains: {max: 1}
flow:
- step: synth
- step: sift_prep        # design rules, test-mode fixes, scan ports
- step: floorplan
- step: sift_scan        # flip-flops become scan flip-flops
- step: physical
- step: place
- step: sift_stitch      # the chain, stitched on the placed design
- step: cts
- step: route_analog
- step: route_digital
- step: route_repair
- step: fill
- step: extract
- step: signoff          # sipath's checks plus sift_chain, sift_equiv, sift_timing
- step: sift_atpg        # stuck-at patterns from the signed-off netlist
- step: sift_replay      # patterns replayed; STIL, testbench, report
```

Three things make this a SiFT flow:

- `plugins: [sipath_sift]` loads SiFT, which registers its steps, checks and
  scores with sipath;
- `extensions.sift` configures it. Here it asks for at most one chain; every
  other key keeps its default;
- the five `sift_*` steps sit in the flow where they need to. `sift_prep`
  needs a netlist, `sift_scan` a floorplan, `sift_stitch` a placement, and
  `sift_atpg` the signed-off netlist, so the patterns are made from the
  layout that tapes out.

Run it:

```bash
python3 -m sipath run design.yaml runs/step1 -v
```

The last lines show sipath's verdict and SiFT's own verdict line:

```text
... sipath INFO attempt sift_atpg.0: ok in 3.4s
... sipath INFO gcd8: DFT PASSED; 2 notes (/.../sift-tutorial/runs/step1/sift_replay/0/sift_report.md)
... sipath INFO attempt sift_replay.0: ok in 10.2s
graph: runs/step1/graph.json
execution completed; verification PASSED; 3 notes
```

`DFT PASSED` is SiFT's verdict: the design rules, the three checks, the
coverage and the replay all passed. Its "notes" are the limits of what was
checked, listed in the report. sipath's own last line counts SiFT's checks
too: a failed SiFT check fails `verification` and the command's exit status.

## Step 2: read the results

sipath keeps every step's attempts in the run folder: `runs/step1/<step>/<attempt>/`.
SiFT's files are in its five steps' folders. Start with the DFT report:

```bash
open runs/step1/sift_replay/0/sift_report.html      # macOS; xdg-open on Linux, or read sift_report.md
```

sipath's own `runs/step1/report.md` also has a "DFT" section with the same
verdict table. Its rows, from step 1's run:

| item | step 1 | what it checks |
|---|---|---|
| design rules | 0 errors, 0 warnings, 0 test-mode fixes | gcd8 is scan-ready as it is: no internal resets, gated or generated clocks |
| scan chains (`sift_chain`) | 1 chain, 28 long | the chain traced cell by cell on the signed-off netlist, as stitched |
| equivalence (`sift_equiv`) | 28 state elements | with test mode off, the design computes what it did before SiFT |
| test-mode timing (`sift_timing`) | shift and capture setup and hold, 9 corners | shift (scan enable 1) and capture meet timing at every signoff corner |
| stuck-at coverage | 100.0 % test coverage, 35 patterns | see below |
| pattern replay | 35 of 35 on Verilator, 35 on Icarus | every pattern simulated on the routed netlist, the one you tape out |

**Coverage.** SiFT grades every stuck-at fault on every cell pin itself: 1,178
faults here. Each one the patterns miss gets a class. Step 1's run:

| class | faults | meaning |
|---|---|---|
| detected | 1,105 | a capture pattern shows it |
| chain | 52 | only shifting shows it: the clock tree, the reset, the scan path |
| blocked | 18 | untestable in test mode: `rst_n` is held at 1 during test |
| redundant | 3 | a SAT solver proves no input can show it |

*Test coverage* counts the detected and chain faults against the testable ones:
100 %. *Fault coverage* counts them against all faults: 98.22 %. Quaigh's own
figure, 97.25 %, is for its own fault list. Every fault is in
`sift_atpg/0/sift_faults.json` with its class and the reason; to list the ones
not detected:

```bash
python3 -c "
import json
d = json.load(open('runs/step1/sift_atpg/0/sift_faults.json'))
for f in d['list']:
    if f['class'] != 'detected': print(f['class'], f['site'], f['pin'], 'stuck-at', f['stuck'], '-', f['why'])
"
```

**Test time.** The report's "Test time and data volume" table: 35 patterns,
1,043 tester cycles of 100 ns, 0.104 ms. Step 3 shortens that.

**Files for the tester** are in `sift_replay/0/patterns/`:

- `gcd8.stil`, the patterns in STIL (IEEE 1450). Each pattern is a
  `load_unload` that shifts 28 bits into `scan_in_0` while the previous
  response shifts out of `scan_out_0`, then a `capture` cycle:

  ```text
  "pattern 1": Call "load_unload" { "scan_in_0" = 0101101011101011010111110110; "scan_out_0" = HHHLLHLHLLHLHHHLLLLHHHLLLHLL; }
    Call "capture" { "_pi" = 11011010101001001; "_po" = HLLHLLLHH; }
  ```

- `sift_tb.v` and `data/`, a self-checking Verilog testbench for the same
  cycles, which `sift_replay` ran on the routed netlist.

**SiFT's database** is `sift.json`, in every SiFT step's folder. It holds the
scan ports, the holds, the chains in order and the results; each step adds to
the copy it got from the step before. The design-rule findings are in
`sift_prep/0/sift_drc.json`.

## Step 3: more chains, a test-time target and a coverage minimum

One chain of 28 flops takes 29 shift cycles per pattern. Test time is about
patterns × (longest chain + 1) × the shift period (`replay.period`, 100 ns by
default), and the pattern count hardly changes with the number of chains, so
more chains give a shorter test. Instead of picking a count, give SiFT a
target. Change `extensions` in `design.yaml` to:

```yaml
extensions:
  sift:
    chains: {max: 4, test_time_ms: 0.05}
    atpg: {min_coverage: 95}
```

- `chains.max: 4` makes four pairs of scan ports, the most chains `sift_stitch`
  may stitch;
- `test_time_ms: 0.05` asks for a test of at most 50 µs. `sift_prep` estimates
  the pattern count by running ATPG on the prepared netlist, and `sift_stitch`
  takes the fewest chains whose test time, with 10 % headroom, meets the target.
  A run whose final test time misses it fails, like a coverage below the
  minimum;
- `atpg.min_coverage: 95` makes the test coverage a required check. A run below
  it still writes its patterns and report, but its verdict fails and sipath
  exits with an error.

Run it into a new folder, so you can compare it with step 1:

```bash
python3 -m sipath run design.yaml runs/step3 -v
```

`sift_stitch` chose 3 chains (10, 9 and 9 flops), the fewest that meet the
target: `sift_prep` estimated 31 patterns, 35 with the headroom, so 0.04 ms.
The fourth scan-out is driven low. The report has two new rows:

| item | status | detail |
|---|---|---|
| stuck-at coverage | passed | test coverage 100.0 %, 32 patterns; minimum 95 % |
| test time | passed | 0.036 ms with 3 chains of up to 10 (target 0.05 ms) |

The test is 362 tester cycles instead of 1,043: almost three times shorter
for the same faults. Coverage is now `passed`, not `reported`, because it has
a minimum to meet.

## Step 4: at-speed test with on-chip clock control

Stuck-at patterns find a net stuck at 0 or 1. They do not find a net that
switches too slowly, because they capture at the slow shift clock. Transition
patterns do: after the load, the clock pulses twice at the functional period.
The first pulse (launch) makes nets switch, the second (capture) catches
whether they switched in time.

Many testers cannot pulse a clock pin twice at 10 ns. With on-chip clock control
the chip makes the two pulses itself from its functional clock, while the
tester shifts on a slow clock of its own. Change the design file to:

```yaml
clock_nets: [sift_occ_clk]
plugins: [sipath_sift]
extensions:
  sift:
    chains: {max: 4, test_time_ms: 0.05}
    atpg: {min_coverage: 95, transition: true}
    at_speed: {mode: occ}
```

- `atpg.transition: true` makes launch-on-capture patterns for slow-to-rise
  and slow-to-fall faults on every cell pin, besides the stuck-at patterns;
- `at_speed.mode: occ` puts a small block at the clock port `clk`: a clock
  gate, a mux and a counter that lets exactly two functional-clock pulses
  through after scan enable falls. It adds three ports: `sift_shift_clk`, the
  tester's slow clock; `sift_at_speed`, which chooses a stuck-at (0) or a
  transition (1) capture; and `test_mode`, which the block needs to tell test
  from function;
- the block's output, `sift_occ_clk`, now drives every flop, so the clock tree
  must start there: `clock_nets` (a top-level key, not under `extensions`)
  tells CTS. `sift_prep` stops and names the net if you leave it out.

```bash
python3 -m sipath run design.yaml runs/step4 -v
```

The report has three new rows:

| item | status | detail |
|---|---|---|
| transition coverage | reported | test coverage 100.0 %, launch-on-capture at 10 ns, 57 patterns |
| transition replay | passed | 57 of 57 patterns on Verilator, 57 on Icarus |
| clock control | passed | 12 of 12 pulse-test checks |

- **Transition coverage.** The at-speed period, 10 ns, is the clock's period
  in `gcd8.sdc`. Fault coverage is 81.96 %, lower than for stuck-at: 133
  faults are proven untestable by launch-on-capture (for example a pin that a
  primary input drives: inputs do not change between the two pulses),
  and the report's "Transition faults" section lists every class. Set
  `atpg.transition_min_coverage` to make this a required check too.
- **Clock control.** `sift_replay` simulates the block on the routed netlist
  with the PDK's models: two pulses after each fall of scan enable, at four
  different phases of the functional clock; none when scan enable rises; the
  slow clock alone in shift and stuck-at capture; the functional clock when
  test mode is 0.
- **Files.** The transition patterns have their own STIL and testbench in
  `patterns/transition/`. The tester runs the functional clock free on `clk`,
  and after each load waits 8 of its periods while the block pulses.

The stuck-at patterns now shift and capture on `sift_shift_clk`.

## Step 5: everything through JTAG

So far the tester needs scan pins: scan enable, four scan-ins, four scan-outs,
test mode, and the clock control's two ports. A chip often has no pins to spare.
With JTAG-only access SiFT adds an IEEE 1149.1 TAP and a boundary register, and
reaches the chains, the test mode and the clock control through the TAP's five
pins alone. Add three keys, and drop the test-time target:

```yaml
clock_nets: [sift_occ_clk]
plugins: [sipath_sift]
extensions:
  sift:
    chains: {max: 4}
    atpg: {min_coverage: 95, transition: true}
    at_speed: {mode: occ}
    access: jtag
    boundary_scan: {enable: true}
    tap: {idcode: '0x1234567f'}
```

- `boundary_scan.enable` puts a boundary cell on every functional pin but the
  clock and the reset, and a TAP with pins `tck`, `tms`, `tdi`, `tdo` and
  `trst_n`. `sift_prep` writes its BSDL file;
- `access: jtag` takes the scan pins away. The TAP's private instruction SCAN
  puts the chains between TDI and TDO, after the boundary register; SCAN_AS
  does the same with at-speed capture on, for the transition patterns. The
  clock control's slow clock is then TCK;
- `tap.idcode` is the 32-bit value the TAP's IDCODE instruction returns. Bit 0
  must be 1;
- the target goes because through the TAP every pattern shifts through one
  long register, TDI, the boundary cells and every chain in turn, at TCK. More
  chains no longer shorten the test. With `access: jtag` a target is judged on
  that time, and 0.05 ms cannot be met at the default 100 ns TCK: the run below
  takes 0.185 ms.

```bash
python3 -m sipath run design.yaml runs/step5 -v
```

The verdict table now checks the TAP too:

| item | status | detail |
|---|---|---|
| design rules | passed | 3 test-mode fixes: test mode, the slow clock and at-speed select come from the TAP |
| boundary scan | passed | 82 of 82 JTAG self-test checks through the TAP pins (26 cells; IDCODE, BYPASS, SAMPLE, PRELOAD, EXTEST, INTEST) |
| patterns through JTAG | passed | 8 of 8 patterns (of 30) through the TAP's SCAN instruction; 54-bit data register; the SVF takes 0.185 ms |
| transition patterns through JTAG | passed | 8 of 8 patterns (of 56) through SCAN_AS, `clk` at 10 ns running free; the SVF takes 0.338 ms |

- **The data register** under SCAN is 54 bits: 26 boundary cells and the 28
  flops.
- **The SVF files**, `patterns/gcd8.svf` and `patterns/transition/gcd8_transition.svf`,
  are what a JTAG probe plays. The stuck-at one selects SCAN with
  `SIR 4 TDI (4)`, then has one `SDR` per pattern that loads it and checks the
  previous pattern's response:

  ```text
  SIR 4 TDI (4);
  SDR 54 TDI (073d801e5cad46);
  SDR 54 TDI (12bc401f6356e5) TDO (00000cae1cb826) MASK (00003fefffffff);
  ```

- **Replay through the TAP.** `sift_replay` plays the first 8 patterns of each
  SVF through the five TAP pins on the routed netlist, with the PDK's cell
  models (`replay.jtag_sample`; 0 replays them all). That checks the TAP, the
  hookup and the chains together, as a probe would.
- **The BSDL** for boundary-scan tools is `sift_prep/0/gcd8.bsdl`.

The analyses still see the chains on ports: SiFT cuts the TAP's internal test
nets into ports again (the *access view*), so ATPG, the checks and the direct
replay run as in step 4. The test through JTAG takes longer, 0.185 ms for the
stuck-at patterns instead of step 4's 0.037 ms through scan pins, but needs no pin
besides the TAP's.

## Step 6: scan compression

Shifting is most of the test time, and it is set by the longest chain. Scan
compression puts many short internal chains behind a few scan pins: a
decompressor (an LFSR) spreads each pin's bits over the chains, and an XOR
compactor folds the chains' outputs back onto the scan-out pins. ATPG works
through both, so its patterns are already the bits the pins carry.

Compression also works with transition faults, clock control, a test-time
target and the TAP (see [with SiFT's other features](sift.md#with-sifts-other-features)).
Through the TAP it needs `chains.max: 1` and no `x_mask`, and a load can't be
shorter than the boundary register, which on a block as small as gcd8 leaves
little to gain. To see the codec on its own, go back to step 3's design file
(no `clock_nets`, no clock control, no TAP) and replace its chains with a
codec:

```yaml
extensions:
  sift:
    chains: {max: 1}
    compression: {chains: 4, lfsr_bits: 8}
    atpg: {min_coverage: 95}
```

- `chains.max: 1` is now the number of scan pins: one scan-in, one scan-out;
- `compression.chains: 4` stitches four internal chains of 7 behind them;
- `lfsr_bits: 8` gives an 8-bit LFSR, enough for one pin and a small design
  (the default is 24). Each load takes a few more shifts than the longest
  chain, the LFSR's warm-up.

```bash
python3 -m sipath run design.yaml runs/step6 -v
```

The report has a new row, and the coverage row has changed:

| item | status | detail |
|---|---|---|
| scan compression | reported | 4 internal chains behind 1 scan-in and 1 scan-out pin: 13 shifts per load (7 + 6 of LFSR warm-up), 28 with the same pins and no codec (2.2×); codec 31 cells; 17 faults lost to compression |
| stuck-at coverage | passed | test coverage 98.55 %, 17 missed, 35 patterns; minimum 95 % |

Compare it with step 1, which used the same two scan pins without a codec:

| | step 1 | step 6 |
|---|---|---|
| shifts per load | 28 | 13 |
| tester cycles | 1,043 | 503 |
| test data | 2,870 bits | 1,820 bits |
| test coverage | 100 % | 98.55 % |

The price is coverage. One pin carries 13 bits per load for 28 flops, so not
every combination of flop values can be loaded, and the XOR compactor can hide
two errors that cancel. SiFT proves every fault the codec leaves untestable
again without the codec; the 17 that are testable there count as *missed*,
not untestable, so the coverage figure stays honest. gcd8 is too small for
compression to pay: on picorv32 (1,596 flops), 40 chains behind 2 pins and a
24-bit LFSR cut the test data 11.3× and the test time 31× with no coverage
lost (see [scan compression](sift.md#scan-compression)).

The STIL and the testbench shift the pin streams. They start with one clock
cycle with scan enable low, which clears the LFSR, since it powers up
unknown.

## Where to go next

- **Your own design.** Start from step 1's design file with your RTL. If
  `sift_prep` reports design-rule errors, read its `sift_drc.json` and the
  [design rules](sift.md#design-rules-and-test-mode-fixes); `examples/dftbad_sift.yaml`
  has one of each problem SiFT fixes. Hold mode pins with
  [test constraints](sift.md#test-constraints), and see
  [troubleshooting](sift.md#troubleshooting) for the common messages.
- **A real chip.** The OpenFrame template makes a ChipFoundry OpenFrame project
  with the TAP on GPIO pads and runs it through signoff and the frame's
  precheck: see [an OpenFrame chip](sift.md#an-openframe-chip).
- **A bigger design.** `examples/picorv32_sift.yaml` runs a 1,596-flop CPU. The
  guide's [results](sift.md#results) show what each feature does there.
- **Choosing by score.** Run `sift_stitch` as variants and let
  `sift_least_test_time` or `sift_shortest_chains` pick (see [chains](sift.md#chains)).
- **What SiFT does not do yet:** see [limits](sift.md#limits).
