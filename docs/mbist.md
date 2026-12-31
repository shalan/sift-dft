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
