# SRAM self-test

The standalone `sift_march` controller performs a **destructive** March C− test. It
overwrites every word, including on a run that is later aborted. Quiesce other
clients before granting ownership and reinitialize the memory before use.

The synchronous single port accepts one enabled operation per rising edge.
`mem_write` selects a full-word write. Reads have a fixed positive latency L
in clock edges. The controller keeps the address through the comparison and
can issue the next write on that edge. The final read has a comparison edge
of its own. Width and depth are positive, including non-power-of-two depths.

| Direction | Operations at each address, in order |
|---|---|
| Up | Write zeros |
| Up | Read zeros, write ones |
| Up | Read ones, write zeros |
| Down | Read zeros, write ones |
| Down | Read ones, write zeros |
| Up | Read zeros |

For N words this is 10N port operations over N × (6 + 5L) busy cycles.
These backgrounds do not exercise every intra-word coupling fault.
Pulse `start` for one cycle when idle. The first mismatch latches the address,
expected and observed words. The test continues to the end. A completed test
passes only with `done` set and `failed` and `aborted` clear. Abort inhibits
writes immediately and cancels the active test on the next edge. Active-low
asynchronous reset invalidates the result. Either a new run or reset clears
the previous diagnosis.

With Icarus Verilog and Yosys on PATH, run
`python3 -m unittest discover -s tests -p test_march.py -v`. This checks
synthesis and compares the port trace against an independent sequence for
healthy and faulty memories, including abort and reset during a pending read.

## JTAG access

The optional MBIST configuration in [the example](../examples/mbist/mbist.yaml)
binds one instance by its exact synthesized name and cell master. Only
single-port rising-edge RAMs on a direct functional clock with separate
read and write data are supported. Buses are zero-based and contiguous.
Declare the fixed read latency and the polarity of chip enable, write
enable and any write-lane mask. Check the declared depth against the memory
data sheet. The address pin count alone cannot prove it.

Before insertion, SiFT checks every Liberty signal input, including each
mask lane and auxiliary controls such as sleep. Each bit needs a driven
functional binding or a known binary tie. For unconfigured inputs only
ties are supported. Verify that these select normal operation with all
write lanes enabled. Supply Liberty bus widths using a bus type or a
complete list of member pins, by bit or as a range (`din0[31:0]`). Missing or conflicting widths,
floating bits and bidirectional pins are rejected. Power and ground
groups and internal nodes are outside the signal interface. The example
uses a structural Liberty stub with directions and widths only.

TCK clocks the SRAM during the test, through the mux in front of its clock
pin. Declare it in the design's SDC and name it in `clock_nets`, so that the
layout and signoff time the test paths:

```tcl
create_clock -name tck -period 100 [get_ports tck]
set_clock_groups -asynchronous -group clk -group tck
```

`sift_prep` refuses `mbist` without a clock on TCK. The replay has no delays,
so it cannot find a hold violation at the SRAM pins. When `sift_prep` adds the
port, SiPath reports the line as unmatched at synthesis and applies it after.

Use JTAG-only access without the on-chip clock controller. **Park the
functional clock low** and quiesce other clients before selecting the private
four-bit instruction 0110. Keep it low through deselection and reset. The
TAP selects ownership on TCK falling, clocks the RAM with TCK and blocks
writes while idle. SCAN disables functional memory accesses. The rest of
the TAP retains its original instruction assignments. With MBIST omitted,
0110 still selects BYPASS.

The data register shifts least-significant bit first. With A address bits
and W data bits, its length is 36 + A + 2W. Capture snapshots the following
fields from least significant to most significant.

| Field | Bits |
|---|---|
| Busy, done, sticky failure, aborted | One each, bits 0–3 respectively |
| First failing address | A |
| Expected, then observed data | W each |
| Busy cycles | 32 |

Shift the full register before Update-DR. A zero-extended 0xA5 starts the
test and 0x5A requests abort. Poll by shifting in zeros. Other values or
lengths have no effect. Stay in Run-Test/Idle for the specified cycle count
to finish without polling. Leaving MBIST while busy cancels the operation.
TRST_N clears status. Test-Logic-Reset releases ownership. Always issue a
new start for each run. Return to BYPASS before restarting the core.

Run `python3 -m unittest discover -s tests -p test_mbist.py -v` to check the
generated wrapper through its pins. The regression includes masked functional
writes before and after MBIST, blocked writes under SCAN, short commands,
abort, reset, and first-failure readback.

## Replay and results

For a runnable demonstration, install SiPath and SiFT, Yosys, Icarus and the
SKY130 HD library. From the checkout, run

```sh
python3 examples/mbist/run.py runs/mbist --sky130 "$PDK_ROOT/sky130A"
```

The example runs `sift_prep` on the small bank and checks its design rules.
It maps the TAP and March controller, checks functional equivalence at
the RAM pins, then drives the generated sequence through TCK, TMS, TDI and
TRST_N and decodes TDO. The example requires no place and route.
The healthy 16×8 model produces the following fields in `sift_mbist.json`.

```json
{"instance":"ram","pass":true,"cycles":176,"done":true,"failed":false,"aborted":false}
```

To see the first failure, run `vvp -n runs/mbist/sift_mbist.vvp +fault=1`.
The fixture sticks bit 0 low at word 7. The expected word is 0xff and the
observed word is 0xfe. The regression decodes this case and the other
injected faults automatically.

For an existing scan design, include the [settings](../examples/mbist/mbist.yaml)
in the design file, adapt the pins and run through `sift_replay`. Put the
SRAM's functional Verilog in `rtl_data` using a unique basename. Set
`mbist.model` if the name differs from the master plus `.v`. The file must
provide the required macro definitions for simulation. SiFT uses Icarus
with that model for all replays. The additional MBIST replay uses the final
netlist and emits a separate SVF, testbench, log, JSON and required
`sift_mbist` result. A timeout, unknown response, missing acknowledgment,
wrong cycle count or mismatch prevents a pass. Simulator errors, fatal
diagnostics and failed assertions override completion even on a zero exit
code. The report retains the first such line in `first_diagnostic`.
Other macro instances are
listed as untested. Logic ATPG coverage is unchanged by the MBIST outcome.
