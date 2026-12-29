# How the simulation works

[Project README](../../README.md) · Run commands from the repository root.

For a first pass, run a small workload with a packet replay and follow
packet 0 from the gateway to its destination. Run this after [building
BookSim](../../README.md#build-and-run).

```bash
.venv/bin/python run_fft.py --n 10 --topology star --interleaved --memory ddr3 --animation --packet 0
```

The simulator models timing and data movement. It does not evaluate
numerical FFT coefficients. Compact mode schedules the workload in one
BookSim run. Legacy mode uses an explicit dependency trace and iterative
timing updates, with ideal memory and one square transform on the full board.

## Packet and block ownership

[fft_dimensions()](../../run_fft.py#L122) splits the exponent into two
block lengths, M1 = 2^ceil(n/2) and M2 = 2^floor(n/2). The first phase
has M2 blocks of M1 samples and the second has M1 blocks of M2 samples.
For P active cores, the owner is the physical core at rank
`block_id % P` in the sorted active list.

In compact mode, one sample occupies one packet and one network flit.
IDs start at zero. Within each transform the first N IDs are inputs,
then N − N/P exchanges, then N outputs. The second transform adds
3N − N/P to its packet IDs. Interleaving changes injection order only.

For n = 10 on the eight-core star, 32 input samples form one block.
Packets 0–31 belong to core 0, packets 32–63 to core 1 and so on. With
interleaving the first IDs sent are 0, 32, 64, 96, 128, 160, 192 and 224.
Phase-one block u sends output q to phase-two block q at position u.
Equal owners keep the sample locally. For block 0, outputs 0, 8, 16 and
24 stay local. The first remote exchange gets packet ID 1,024. The entire
FFT has 1,024 + 896 + 1,024 = 2,944 packets.

## Static planning and dynamic timing

| Decision | When | Implementation |
|---|---|---|
| Block sizes, arithmetic cycles, active cores and input permutation | Before BookSim | [Runner](../../run_fft.py#L155) and [Core.block()](../../fft_core.py#L34) |
| Cache line order, hits, misses, read-ahead and dirty evictions | Once per phase plan in Python | [Memory.program()](../../fft_memory.py#L33) |
| SRAM port cycles, transfer sizes and clock conversions | Before BookSim | [Memory.build()](../../fft_memory.py#L92) |
| Packet arrivals, buffer admission and input stores | During simulation | [retire()](../../booksim2/src/fft_workload.cpp#L316) and [store()](../../booksim2/src/fft_workload.cpp#L212) |
| DRAM contention, actual transfer finish and core wake-up | During simulation | [transfer()](../../booksim2/src/fft_workload.cpp#L140) and [resume()](../../booksim2/src/fft_workload.cpp#L242) |
| Block completion, output readiness, network injection and routing | During simulation | [emit()](../../booksim2/src/fft_workload.cpp#L278) and [TrafficManager](../../booksim2/src/trafficmanager.cpp#L1229) |

With fixed parameters, two blocks of the same size have the same cache
plan. Their elapsed times can differ because packets and competing stores
arrive at different times. Network traffic cannot change the precomputed
hit sequence. The model assumes a fresh cache for each block.

## Follow a block through the code

1. [run_fft.py](../../run_fft.py#L623) builds the plan for each phase.
   [compact_run()](../../run_fft.py#L192) attaches the plans to the temporary
   BookSim workload JSON. The file lives under
   `booksim2/src/rc_traces/kintex_fft.json` inside the temporary run directory.
   The runner removes this directory when it exits.
2. [TrafficManager](../../booksim2/src/trafficmanager.cpp#L613) creates
   [FftWorkload](../../booksim2/src/fft_workload.cpp#L8). Its
   [state](../../booksim2/src/fft_workload.hpp) includes pending blocks,
   one bus timestamp and program position per active core, and an event queue.
3. The [receive buffer](../memory/README.md#receive-buffers-and-backpressure)
   must have room before the destination router can eject a sample.
   When a packet [retires](../../booksim2/src/trafficmanager.cpp#L1186),
   the scheduler updates the input count. In DDR3 mode, the fourth arrival
   for each group of four adjacent samples commits the final 16-byte burst. A
   phase-one output that stays local schedules its own store event
   without consuming a network packet.
4. [runReady()](../../booksim2/src/fft_workload.cpp#L258) waits for the
   block's inputs and the previous block on that core. The earliest start
   is the later of the final input completion and the core's free time.
   Blocks on a core run in assigned order.
5. Before injection each network tick, [the traffic manager](../../booksim2/src/trafficmanager.cpp#L1229)
   calls [advance()](../../booksim2/src/fft_workload.cpp#L232).
   It processes due events. A negative sample marker resumes the cache
   program. A nonnegative sample index delivers a local result.
6. Each program step schedules its own completion. Once all steps finish,
   the scheduler releases outputs one sample per network cycle. A queued
   packet may wait for injection even after its release cycle. A busy bus
   can therefore delay downstream blocks and the host's final output.
7. [The runner](../../run_fft.py#L211) validates the block records and
   separates arithmetic from stalls. [report_memory()](../../fft_memory.py#L100)
   writes the [memory counters](../memory/README.md#memory-reports).
   With ideal memory, the scheduler skips the cache program and adds the
   arithmetic delay directly to the block start.

## Inspect a real plan

In the workload JSON, positive entries count local network cycles including
arithmetic and SRAM stalls. Negative entries encode the byte count of a
blocking DDR transaction. Reads and writebacks share the same timing rule.
Input stores are issued separately as data arrives.

```bash
.venv/bin/python - <<'PY'
from fft_core import Core
from fft_memory import Memory

for size in (32, 512, 1024):
    delay = Core().block(size, 500)[2]
    steps, counters = Memory().program(size, delay, 500, 500)
    print(size, steps, counters)
PY
```

For 32 samples the plan is `[-128, 32, 32, 32, 32, 32]`. The first step
reads 128 bytes in 40 cycles on an idle bus. The next five steps each
cost 28 arithmetic cycles plus four SRAM cycles. This gives 200 cycles
after the input barrier, before any extra bus contention. A 1,024-point
block starts with sixteen `-256` entries followed by ten `900` entries.

See [the memory tests](../../tests/test_fft_memory.py) for executable
checks of the barrier, latency, throughput, cache and accounting rules.
The [packet tests](../../tests/test_fft_single_pass.py) cover routing,
core ownership, local transfers and replay.
