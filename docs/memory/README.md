# Private DDR3 and memory settings

[Project README](../../README.md) · Run commands from the repository root.

**The cache access sequence is static. The DDR schedule is dynamic.**
Python finds the reads and writebacks for each FFT block size. BookSim
computes when each transfer finishes using that core's current bus state.
See the [cache walkthrough](../cache/README.md) for line accesses and the
[source walkthrough](../simulation/README.md) for the event loop.

## Enable private memory

Use compact mode and rebuild BookSim after updating. The example gives each
of eight cores its own DDR3 chip and 16 KiB SRAM cache. Changing any memory
setting enables DDR3. Omit all memory flags or use `--memory ideal` alone
to reproduce the original timings.

```bash
make -C booksim2/src -j4
.venv/bin/python run_fft.py --n 19 --ffts 2 --topology star --interleaved --memory ddr3 --cache-kib 16
```

| Option | Default | Meaning per active core |
|---|---:|---|
| `--cache-kib` | 16 | SRAM capacity in KiB, with room for at least two lines |
| `--cache-line-bytes` | 64 | Power of two, at least 16 bytes. A 64-byte line holds 16 complex samples |
| `--prefetch-lines` | 4 | Maximum adjacent lines fetched together on a miss. Use 1 to disable read-ahead |
| `--sram-cycles` | 2 | Read or write latency in core cycles |
| `--sram-bytes-per-cycle` | 32 | Width of each pipelined port, one read and one write |
| `--dram-latency-ns` | 40 | Assumed first-data latency per request in ns |
| `--dram-bandwidth` | 3.2 | Decimal GB/s shared by reads and writes on one chip |

DDR3-1600 ×16 gives 1,600 million transfers/s × 2 bytes = 3.2 GB/s peak.
The [ISSI DDR3 timing table](https://www.issi.com/WW/pdf/43-46TR16640B-81280BL.pdf#page=56)
lists 13.75 ns each for precharge, activation to read and read to first data
at 11-11-11. Their sum is 41.25 ns for a row conflict. The 40 ns default
is a rounded modeling assumption. Calibrate both settings with board data.

## From a packet to a completed block

1. Each core combines four adjacent input samples into one 16-byte DDR store.
   Independent stores can overlap command latency but contend for the same
   data bus. Both phases wait for all stores for the block, including local
   exchange samples. Different cores never share a DRAM bus.
2. The core loads contiguous runs of missing lines on demand. Read-ahead
   stops at a resident line, half the cache or the end of the block. Each
   radix-2 stage visits lines in butterfly partner order. A full cache evicts
   the least recently used line, writing modified data back to DDR.
3. Cache transfers block execution. Within each stage SRAM streaming can
   overlap arithmetic. The model charges the slower of arithmetic and port
   service, plus the first read and final write latency. Final outputs
   stream directly to the packet queue and the block's cache is released.

The model assumes enough space to combine incoming writes. It does not
simulate DRAM commands, bank conflicts, refresh, controller queue limits,
twiddle storage or SRAM bank conflicts. Cache capacity covers the in-place
sample working set only. These are estimates for this scheduling policy.

## Latency and throughput

The [Python planner](../../fft_memory.py) converts the settings to network
cycles. For a network clock of F MHz, latency L ns and bandwidth B GB/s,

```text
first_data_cycles = L × F / 1000
cycles_per_byte   = F / (1000 × B)
```

At 500 MHz, one cycle lasts 2 ns. The defaults give 20 cycles of latency and
0.15625 cycles/byte, or 6.4 bytes per network cycle. Changing `--core-mhz`
alone leaves those values unchanged.

| Request | First data | Data bus time | Completion from cycle 0 on an idle bus |
|---|---:|---:|---:|
| 16 B input store | 20 | 2.5 | 23 |
| 64 B cache line | 20 | 10 | 30 |
| 256 B fetch | 20 | 40 | 60 |
| 1,024 B transfer | 20 | 160 | 180 |

Each row assumes one request. Four separate blocking 64 B reads take
4 × 30 = 120 cycles on an idle bus. A single 256 B request pays the first-data
latency once and takes 60 cycles.

## How contention changes completion

[DDR transfers in BookSim](../../booksim2/src/fft_workload.cpp#L137)
use one `busFree` timestamp per core. Reads and writes share the bus.

```text
data_start = max(busFree, request_cycle + first_data_cycles)
busFree    = data_start + transfer_bytes × cycles_per_byte
completion = ceil(busFree)
```

The controller retains fractional bus time. Only the event that wakes the
core or marks a store complete rounds up to a whole network cycle.

| Example request | Issue | First possible data | Actual data interval | Completion |
|---|---:|---:|---|---:|
| Core 0, 256 B | 0 | 20 | 20–60 | 60 |
| Core 0, independent 256 B | 10 | 30 | 60–100 | 100 |
| Core 1, independent 256 B | 10 | 30 | 30–70 | 70 |

The second request on core 0 waits 30 extra cycles. The table illustrates
independently issued requests. In the FFT scheduler incoming stores can
pipeline. A blocking cache read must finish before that core issues its
next cache operation. A stalled core leaves other cores and routers running.

## Memory reports

The runner writes one row per active core to `results/fft_memory.csv` or
`results/fft_pair_memory.csv`. The performance JSON also records settings,
phase start cycles and per-core counters. The terminal shows averages.

| Counter | Interpretation |
|---|---|
| `line_hits`, `line_misses`, `line_hit_pct` | Demand lookups across all stages. Hit percentage is 100 × hits / (hits + misses) |
| `read_requests`, `writebacks` | Contiguous fetch requests and dirty line evictions |
| `dram_read_bytes` | All fetched bytes, including read-ahead |
| `dram_write_bytes` | Input stores in both phases plus dirty evictions |
| `dram_bus_pct` | 100 × (read bytes + write bytes) × cycles per byte / host cycles |
| `sram_stall_cycles` | Port time and latency beyond arithmetic, in network cycles |
| `dram_stall_cycles` | Block duration minus arithmetic and SRAM stalls, including contention during cache transfers |

A low DDR bus percentage can coexist with long stalls because latency can
leave the bus idle. Input store completion can delay block start. That wait
appears in elapsed time outside the in-block counters. Compare the
[measured cache sizes](../benchmarks/README.md#memory-benchmark-on-the-eight-core-star).
