# Benchmark results

[Project README](../../README.md) · Run commands from the repository root.

## 2¹⁹-point FFT benchmark

The topology and core-count tables use ideal memory. Each BookSim run streams **two 524,288-point FFTs** through eight cores
on `star` and 32 cores on the other layouts. Each core runs at
**500 MHz with 8 parallel butterflies per core**. The network runs at 500 MHz
(2 ns per cycle) with 8 virtual channels per input and 16 flits per channel.
PCIe Gen3 ×8 uses 85% payload efficiency.

| Topology | Input order | FFT 1 latency (cycles) | Completion gap (cycles) | Total cycles | Total ms | Average FFT/s |
|---|---|---:|---:|---:|---:|---:|
| `full` | Block-first | 2,384,710 | 1,856,440 | 4,241,150 | 8.482 | 235.8 |
| `full` | Interleaved | 1,061,914 | 589,720 | 1,651,634 | 3.303 | 605.5 |
| `striped` | Block-first | 2,157,562 | 1,623,245 | 3,780,807 | 7.562 | 264.5 |
| `striped` | Interleaved | 1,061,874 | 589,695 | 1,651,569 | 3.303 | 605.5 |
| `ring` | Block-first | 2,386,870 | 1,855,806 | 4,242,676 | 8.485 | 235.7 |
| `ring` | Interleaved | 1,065,540 | 759,693 | 1,825,233 | 3.650 | 547.9 |
| `mixed` | Block-first | 1,969,502 | 1,436,351 | 3,405,853 | 6.812 | 293.6 |
| `mixed` | Interleaved | 1,073,340 | 988,496 | 2,061,836 | 4.124 | 485.0 |
| `cube` | Block-first | 2,572,928 | 2,035,073 | 4,608,001 | 9.216 | 217.0 |
| `cube` | Interleaved | 1,064,052 | 697,594 | 1,761,646 | 3.523 | 567.7 |
| `star` | Block-first | 2,625,556 | 2,084,971 | 4,710,527 | 9.421 | 212.3 |
| `star` | Interleaved | 1,219,285 | 1,089,619 | 2,308,904 | 4.618 | 433.1 |

The completion gap measures the time between the last host output samples
of FFT 1 and FFT 2. Total time covers both FFTs from the
first host input to the last host output. Average throughput is two divided
by that total in seconds.

Interleaving reduced total time on every layout. With interleaving, `striped`
and `full` finished just 65 cycles (130 ns) apart.

To reproduce a row, replace `full` with the topology name and omit
`--interleaved` for block-first input.

```bash
.venv/bin/python run_fft.py --n 19 --ffts 2 --core-mhz 500 --parallel 8 --topology full --interleaved
```

### Using 16 of the 32 cores

Use `--active-cores 16` in compact mode to keep the same board and distribute
blocks cyclically over half the cores. The default is 32. Each router uses its
first half of attached cores. On `full`, these are 0–3, 8–11, 16–19 and 24–27.
Gateway 32 and all links remain in place. Rebuild BookSim after updating.

```bash
make -C booksim2/src -j4
.venv/bin/python run_fft.py --n 19 --ffts 2 --active-cores 16 --topology full --interleaved
```

Total host-to-host cycles for two FFTs with the benchmark settings above

| Input order | 32 active cores | 16 active cores | Time increase |
|---|---:|---:|---:|
| Block-first | 4,241,150 | 4,272,850 | 0.75% |
| Interleaved | 1,651,634 | 1,731,043 | 4.81% |

Each active core handles 32 first-pass and 64 second-pass blocks per FFT
with 16 cores, twice the work per core. Exchange traffic falls from 507,904
to 491,520 packets per FFT. Input and output remain 524,288 packets each.

### Using two fully populated inner routers

On `full`, `--active-routers 2` selects all eight cores on each of routers
33 and 34 (cores 0–15). Gateway 32 retains the original two-lane connection
to each active router. Routers 35 and 36 stay visible in replay. The runner
checks that no active path uses them. This models traffic only, without
power gating or lane reassignment.

```bash
.venv/bin/python run_fft.py --n 19 --ffts 2 --active-routers 2 --interleaved
```

Both configurations use 16 active cores and the same two-FFT benchmark.

| Input order | Four routers × four cores (cycles) | Two routers × eight cores (cycles) | Time increase |
|---|---:|---:|---:|
| Block-first | 4,272,850 | 4,352,477 | 1.86% |
| Interleaved | 1,731,043 | 1,847,809 | 6.75% |

With interleaving, two routers finish the first FFT sooner (1,064,733 vs
1,084,119 cycles), but the completion gap increases from 646,924 to 783,076
cycles. The second FFT's exchange spans 267,656 cycles with two routers
compared with 126,929 cycles with four.

## Memory benchmark on the eight-core star

Use the [private memory settings](../memory/README.md) to compare two
interleaved 2¹⁹-point transforms at 500 MHz with eight parallel butterflies
per core. The DDR3 rows below use unlimited receive buffering.

```bash
.venv/bin/python run_fft.py --n 19 --ffts 2 --topology star --interleaved --memory ideal
.venv/bin/python run_fft.py --n 19 --ffts 2 --topology star --interleaved --rx-buffer-samples 0 --cache-kib 16
.venv/bin/python run_fft.py --n 19 --ffts 2 --topology star --interleaved --rx-buffer-samples 0 --cache-kib 2
```

Save the reports between runs to keep all three sets of results.
DDR traffic and cache hit rates are per-core averages across both FFTs.

| Memory | Host cycles | Total ms | Line hit rate | DDR read + write per core | Compute utilization |
|---|---:|---:|---:|---:|---:|
| Ideal | 2,308,904 | 4.618 | — | — | 94.38% |
| DDR3 + 16 KiB | 2,498,919 | 4.998 | 97.37% | 2 MiB | 87.20% |
| DDR3 + 2 KiB | 5,797,157 | 11.594 | 84.87% | 11 MiB | 37.59% |

The larger block occupies 1,024 × 4 bytes = 4 KiB. For this workload,
4 KiB and 16 KiB produce identical cache hit and miss counts. At 2 KiB the first
phase repeatedly spills intermediate data.

DDR3 runs write `results/fft_memory.csv` or `results/fft_pair_memory.csv`
and include memory settings and counters in the performance JSON. Hit rate
counts line lookups per stage, including hits on prefetched lines. DDR bus
utilization counts transferred bytes against peak bandwidth over the full
run. Block duration includes memory stalls. Core utilization counts arithmetic
only. Waiting for input stores before a block starts is outside its stalls.


## Receive buffer comparison

Two interleaved 2¹⁹-point FFTs on the eight-core star, 500 MHz, eight parallel
butterflies per core, 16 KiB cache, 3.2 GB/s DDR3 and 40 ns first-data latency.
Change the sample count to reproduce a row. A value of 0 selects the previous
unlimited DDR3 receiver.

```bash
make -C booksim2/src -j4
.venv/bin/python run_fft.py --n 19 --ffts 2 --topology star --interleaved --memory ddr3 --cache-kib 16 --rx-buffer-samples 256
```

| Slots per core | Peak slots used | Blocked cycles per core (mean) | Total cycles | Total ms | FFT/s |
|---|---:|---:|---:|---:|---:|
| Unlimited | 162 | 0.0 | 2,498,919 | 4.997838 | 400.2 |
| 4 | 4 | 1,427,279.4 | 2,693,516 | 5.387032 | 371.3 |
| 64 | 64 | 84,691.6 | 2,499,087 | 4.998174 | 400.1 |
| 256 | 162 | 0.0 | 2,498,919 | 4.997838 | 400.2 |
| 1024 | 162 | 0.0 | 2,498,919 | 4.997838 | 400.2 |

The default 256 slots hold the observed peak of 162 samples. At 64 slots,
blocked launches overlap other work, adding only 168 cycles to the batch.
At four slots, the batch takes 7.79% longer. These results depend on the
[partial write policy](../memory/README.md#receive-buffers-and-backpressure)
and the selected traffic pattern.

## Two 12-core routers versus star

With the same two interleaved 2¹⁹-point FFTs and 256 receive slots per core
as above, [dual12](../topologies/README.md#two-routers-with-12-cores-each-dual12)
finished in 1,858,951 cycles (3.717902 ms, 537.9 FFT/s). The eight-core star
took 2,498,919 cycles (4.997838 ms, 400.2 FFT/s). The 25.6% reduction includes
the increase from 8 to 24 compute cores and private DDR3 channels.
