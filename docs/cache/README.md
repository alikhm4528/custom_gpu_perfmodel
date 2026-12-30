# SRAM timing and cache behavior

[Project README](../../README.md) · Run commands from the repository root.

[FftCache](../../booksim2/src/fft_cache.hpp) tracks the resident lines,
dirty bits and least recently used (LRU) order separately for each core.
Each block starts cold and retains its lines across stages. BookSim computes
the next line address on demand. On a miss, it waits for dirty evictions
and the DDR read before installing any fetched lines. The suspended lookup
then completes without counting another hit or miss.

[The scheduler](../../booksim2/src/fft_workload.cpp#L275) resumes that core
when the transfer finishes. Other cores and incoming stores can proceed.
Hits consume the stage's aggregate SRAM budget. The simulator does not
schedule an individual SRAM event per hit. With fixed settings, equal-size
blocks still have the same hit sequence because the traversal is fixed
and DMA writes bypass the cache. Bus contention changes completion times.

## SRAM ports and clock conversion

Each core has one pipelined read port and one pipelined write port. The
defaults give 32 bytes per port per core cycle and two core cycles of latency
per port. At 500 MHz that is **16 GB/s per direction**. The model assumes
concurrent reading, writing and arithmetic within a stage.

For a block of M complex samples, use 4 bytes per sample. Let R be network
MHz divided by core MHz, W the bytes per port per cycle, L the port latency,
and A the arithmetic time allocated to the current stage in network cycles.

```text
beats           = ceil(4 × M / W)
port_cycles     = ceil((beats − 1) × R)
latency_cycles  = ceil(2 × L × R)
SRAM stall      = latency_cycles + max(0, port_cycles − A)
local stage     = latency_cycles + max(port_cycles, A)
```

The first beat is covered by latency. Subsequent beats consume one port
cycle each. BookSim divides the converted block arithmetic across stages
using differences of cumulative rounded-down totals so no cycles are lost.
Blocking DDR operations add time separately.

### A 1,024-point block at 500 MHz

With eight parallel butterflies and seven cycles per butterfly, each stage
uses 128 batches × 7 = 896 arithmetic cycles. Transferring 4,096 bytes needs
128 beats per port. Read and write latency together add four cycles.

```text
local stage = 2 + max(127, 896) + 2 = 900 cycles
ten stages  = 9,000 cycles = 8,960 arithmetic + 40 SRAM stall
```

At an idle DDR bus, sixteen 256 B fills add 960 cycles. The block then
takes 9,960 network cycles from start to finish. Waiting for the inputs to
reach DDR occurs before this interval. For a narrower port or faster core,
port throughput can dominate the maximum above.

## How BookSim counts cache hits

A 16 KiB cache holds 256 lines of 64 bytes. Each line holds 16 complex
samples. The lookup for sample index i is `floor(4 × i / line_bytes)`.
For a block smaller than one configured line, the effective line is capped
at the block size. Capacity uses whole lines.

1. For zero-based stage s, radix-2 partners are 2ˢ samples apart. When this
   separation is less than a line, BookSim visits lines sequentially.
   Otherwise it alternates partner lines. With 64 B lines and a 32-sample
   separation, it visits 0, 2, 1, 3, 4, 6, 5, 7 and so on.
2. A resident line counts as a hit and moves to the most recent end of the
   LRU list. Every line gets one demand lookup per stage. The model
   does not count separate loads for every butterfly operand.
3. A miss issues one contiguous request starting at that line. The request
   stops at the prefetch limit, half the cache capacity, a resident line or
   the end of the block, whichever comes first.
4. Evict the least recently used lines until the request fits. Each dirty
   victim causes a blocking writeback. Prefetched lines begin clean. A
   processed line becomes dirty except in the last stage, where its result
   streams out. The cache is released at the block boundary.

### First five sequential lookups

| First sample of line | Line | Outcome | DDR read |
|---:|---:|---|---|
| 0 | 0 | Miss | Lines 0–3, 256 B |
| 16 | 1 | Hit on prefetched data | None |
| 32 | 2 | Hit on prefetched data | None |
| 48 | 3 | Hit on prefetched data | None |
| 64 | 4 | Miss | Lines 4–7, 256 B |

A fetch of four lines counts as one demand miss. Prefetching can increase
the hit rate without reducing the total bytes read. Compare requests,
transferred bytes and [DDR stalls](../memory/README.md#memory-reports).

## Why the report shows 97.37%

With four-line fetches and enough space to retain each block, only the
first pass over its lines misses. For a 2¹⁹-point FFT the two phases differ.

| Phase | Blocks per FFT | Lines × stages per block | Hits | Misses | Hit rate per block |
|---|---:|---:|---:|---:|---:|
| 1 | 512 | 64 × 10 = 640 | 624 | 16 | 97.50% |
| 2 | 1,024 | 32 × 9 = 288 | 280 | 8 | 97.22% |

Weight the counts by the number of blocks before dividing. Repeating the
FFT doubles both counts and leaves the rate unchanged.

```text
hits    = 512 × 624 + 1,024 × 280 = 606,208
lookups = 512 × 640 + 1,024 × 288 = 622,592
hit rate = 100 × 606,208 / 622,592 = 97.37%
```

A 4 KiB cache can retain either block. At 2 KiB the second phase still fits
but the first phase must reload data. See the [cache capacity tests](../../tests/test_fft_memory.py).
