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
then N − L exchanges, then N outputs. L counts local samples and equals
the sum over cores of the product of their two phase block counts.
For evenly divided blocks L = N/P. The next transform adds 3N − L to its IDs. Interleaving changes injection order only.

For n = 10 on the eight-core star, 32 input samples form one block.
Packets 0–31 belong to core 0, packets 32–63 to core 1 and so on. With
interleaving the first IDs sent are 0, 32, 64, 96, 128, 160, 192 and 224.
Phase-one block u sends output q to phase-two block q at position u.
Equal owners keep the sample locally. For block 0, outputs 0, 8, 16 and
24 stay local. The first remote exchange gets packet ID 1,024. The entire
FFT has 1,024 + 896 + 1,024 = 2,944 packets.

## Runtime cache and memory timing

1. [Memory.build()](../../fft_memory.py#L32) sends hardware parameters and
   clock rates to [compact_run()](../../run_fft.py#L205). The temporary workload
   contains no cache instructions or predicted counters.
2. [FftWorkload](../../booksim2/src/fft_workload.cpp) creates one private
   cache, receive buffer and DDR bus per active core. The
   [receive buffer](../memory/README.md#receive-buffers-and-backpressure)
   reserves space before a sample leaves the destination router.
3. [store()](../../booksim2/src/fft_workload.cpp#L245) combines input stores.
   [runReady()](../../booksim2/src/fft_workload.cpp#L295) waits for all inputs
   to reach DDR and for the previous block to finish.
4. [FftCache::next()](../../booksim2/src/fft_cache.hpp) looks up lines in
   radix-2 partner order. It returns a blocking writeback, a read, a local
   stage delay or completion. A blocked miss retains its position until
   the operation finishes. Read-ahead lines become resident on completion.
5. [resume()](../../booksim2/src/fft_workload.cpp#L275) issues each transfer
   against the same bus used by incoming stores. [advance()](../../booksim2/src/fft_workload.cpp#L265)
   wakes cores when their transfers or stage delays finish.
6. [emit()](../../booksim2/src/fft_workload.cpp#L319) releases one output
   per cycle. Ideal memory skips the cache and DDR events.
7. BookSim writes per-core counters to the temporary `receivers.json`.
   [The runner](../../run_fft.py#L229) checks arithmetic plus SRAM and DDR
   stalls against measured block durations. [report_memory()](../../fft_memory.py#L39)
   exports the [memory reports](../memory/README.md#memory-reports).

## Inspect runtime counters

```bash
.venv/bin/python run_fft.py --n 10 --memory ddr3
head -2 results/fft_memory.csv
```

At default settings each 32-point block starts with one demand miss
that fetches both 64-byte lines. The other nine lookups hit across five
stages. An idle bus takes 40 cycles for the fill. Five stages of 28
arithmetic and four SRAM cycles each bring the block time to 200 cycles
after its input barrier. Competing DDR writes can extend this time.

See [the memory tests](../../tests/test_fft_memory.py) for executable
checks of the barrier, latency, throughput, cache and accounting rules.
The [packet tests](../../tests/test_fft_single_pass.py) cover routing,
core ownership, local transfers and replay.
