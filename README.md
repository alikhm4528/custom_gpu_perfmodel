# Chiplet FFT Performance Model

This project estimates host-to-host execution time for a distributed FFT across 8, 16 or 32 active compute chiplets. It combines a configurable FFT compute model with cycle-level BookSim network timing and a PCIe Gen3 ×8 transfer model.

## Build and run

On Linux, install Python 3.11 or newer, a C++ compiler, Make, Flex, Bison, and the nlohmann/json headers (`nlohmann-json3-dev` on Debian and Ubuntu). Run these commands from the repository root.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install networkx==3.3
make -C booksim2/src -j4
.venv/bin/python run_fft.py --n 10
```

`--n` sets the FFT length to 2ⁿ samples. For even exponents the phases use equal block sizes. For odd exponents `n = 2k - 1`, phase 1 computes 2ᵏ⁻¹ blocks of size 2ᵏ, and phase 2 computes 2ᵏ blocks of size 2ᵏ⁻¹. For example, `--n 19` uses 512 blocks of 1,024 points followed by 1,024 blocks of 512 points.

The default single-pass simulation starts a block when its inputs and compute core are ready. Samples that stay on the same chiplet bypass the network. The default topology models one PCIe gateway, four inner routers, and 16/32 Gb/s GTY links.

## Configure a run

```bash
.venv/bin/python run_fft.py --n 11 --parallel 8 --core-mhz 500 --vcs 8
```

- `--parallel` sets concurrent butterflies per core. `--butterfly-cycles` overrides the operation-cost model.
- `--vcs` sets virtual channels per input. Edit `vc_buf_size` in [the BookSim configuration](inputs/booksim_configs/kintex_fft.json) to set the depth in flits per channel.
- `--gateway buffered` selects batch transfers. The default gateway streams samples in both directions.
- `--pcie-efficiency` sets the fraction of PCIe capacity available for payload. The default is 0.85.

See `run_fft.py --help` for the full option list. The runner prints host-to-host cycles and stage timings and writes CSV reports in `results/`. For a router-by-router animation, pass `--animation` and follow the [OMNeT++ replay guide](fft-replay/README.md).

## Utilization and compute performance

Rebuild with `make -C booksim2/src -j4` after updating BookSim. Each run prints
a report and writes three files under `results/`. Two consecutive FFTs use
the prefix `fft_pair_` instead of `fft_`. All percentages use the complete
host-to-host interval, including startup and drain.

| Output | Measurement |
|---|---|
| `fft_cores.csv` | Per-core block counts and busy cycles. Each block contributes finish minus start. Waiting and output streaming alone count as idle. The average includes enabled cores only. |
| `fft_links.csv` | Each GTY direction uses BookSim's flit launch count times serialization cycles per flit. PCIe uses payload bytes divided by configured effective bandwidth for each direction. |
| `fft_performance.json` | Run configuration, total modeled arithmetic operations, ideal and achieved GFLOP/s equivalent, and percent of peak. |

The fixed-point model counts each real multiply or add/subtract as one
FLOP-equivalent. By default a butterfly uses seven operations in seven core
cycles. Ideal operations per second equal active cores × parallel butterflies
× core frequency in Hz × operations per butterfly ÷ cycles per butterfly.
Achieved operations per second equal total modeled operations across both
phases and all transforms divided by elapsed seconds. These figures describe
the configured workload. They do not measure floating-point hardware.
With `--compute-cycles`, the ideal rate still uses the butterfly model, so
an artificial delay can produce a rate above that reference.

## Tests

```bash
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest -q tests
```

The tests cover FFT compute timing, packet dependencies, and the single-pass BookSim scheduler. Build BookSim before running the simulation tests.

This work builds on [RapidChiplet](https://github.com/spcl/rapidchiplet) and [BookSim2](https://github.com/booksim/booksim2).

## Two consecutive FFTs

Run `.venv/bin/python run_fft.py --n 10 --ffts 2` to stream two independent
1,024-point inputs back to back. Both transforms share the same cores, network
and full-duplex PCIe interface. Each core completes its work for FFT 1 before
starting FFT 2. Communication can overlap computation.

`results/fft_pair.csv` records host start, finish and latency for each FFT.
The completion interval measures the gap between final results. The batch
throughput counts both transforms over the full elapsed time, including
startup and drain. The runner writes packet and block details to
`results/fft_pair_packets.csv` and `results/fft_pair_blocks.csv`.

## Router layouts and input order

Rebuild BookSim after updating the scheduler. For example, run two interleaved
transforms on the original board with this command sequence.

```bash
make -C booksim2/src -j4
.venv/bin/python run_fft.py --n 19 --ffts 2 --core-mhz 1000 --parallel 16 --topology full --interleaved
```

| `--topology` | Inner routers | Compute links per router | Router connections | GTY lanes used per inner router |
|---|---:|---|---|---:|
| `full` (default) | 4 | 8 × one lane | Fully connected, two lanes per link | 16 |
| `striped` | 4 | 8 × one lane, core i on router i mod 4 | Same as full | 16 |
| `ring` | 4 | 8 × one lane | Two neighbors, two lanes each | 14 |
| `mixed` | 4 | First four cores use two lanes each, remaining four use one each | Two ring neighbors, one lane each | 16 |
| `cube` | 8 | 4 × two lanes | Three hypercube neighbors, two lanes each | 15 |
| `star` | 0 | 8 × one lane directly on the gateway | Gateway routes all exchanges | 16 on gateway |

The gateway reserves eight lanes for PCIe. On `star`, the other eight lanes
connect directly to cores 0–7. All other layouts divide them equally among
the inner routers. Each GTY lane carries 16 Gb/s per direction. The
placements illustrate connectivity and do not check PCB signal integrity.

By default the gateway sends a whole phase-one block at a time. With
`--interleaved`, the host supplies one sample per core, rotating through routers
before returning to the same router. On `full` the core order starts with
0, 8, 16, 24, 1, 9, 17, 25. After all 32 blocks are filled the next group begins.
This assumes the host can supply this order without extra rearrangement cost.
Packet IDs still identify the original samples. Sort the packet CSV by
`injected` to see transmission order.

These options use compact mode. Generated layout and routing inputs are
temporary, leaving the default design intact. Add `--animation` to export
the selected links alongside the replay data.

## 2¹⁹-point FFT benchmark

Each BookSim run streams **two 524,288-point FFTs** through eight cores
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

## Latency, overhead and model accuracy

**Start with packet packing and gateway buffering.** On `full`, changing only
input order reduced simulated two-FFT time by 61.1%. The hardware must sustain
that order for the predicted benefit to hold.

The table uses the 2¹⁹-point benchmark above. **High** means an assumption
could change the bottleneck or topology ranking. **Medium** means the model
includes the main delay but needs hardware calibration. These priorities
estimate the risk of prediction error, not measured hardware speedups.

| System component | How the simulator estimates latency and overhead | What to verify or improve | Priority |
|---|---|---|---|
| Packet format | Each 32-bit complex sample occupies one 128-bit flit. Sample data uses 25% of the transmitted bits. | Measure header and framing costs. Test how many samples for the same destination fit in a flit. | High |
| Gateway and input distribution | PCIe releases samples as they arrive. The gateway can inject one flit per network cycle. Interleaving assumes the host supplies samples in the requested order. | Include host reordering time, finite gateway queues and backpressure into PCIe. | High |
| Routers and contention | BookSim models virtual-channel allocation, switch allocation and traversal at one cycle each, plus contention and credit stalls. Input buffers are finite. Output queues have no configured limit. | Match FPGA output FIFO depths, arbitration and credit return timing. Check stalls under burst traffic. | High |
| Local SRAM and exchange | With 32 cores, each FFT sends 507,904 samples between cores. The other 16,384 stay local. Local transfers consume no network bandwidth and incur no separate SRAM delay. | Model SRAM capacity, port limits and bank conflicts during simultaneous reads and writes. | High |
| FFT phases 1 and 2 | A block waits for every input and a free core. Compute costs 8,960 and 4,032 cycles per block respectively. Results become available one sample per network cycle after compute. | Compare butterfly count, pipeline overlap and output rate against the implemented core. | Medium |
| GTY links | A 128-bit flit takes 4 cycles at 16 Gb/s or 2 at 32 Gb/s. The first beat is included in the one-cycle base link delay. | Measure usable line rate, transceiver delay, lane alignment and clock crossings. | Medium |
| PCIe input and output | Gen3 ×8 at 85% efficiency gives 6.698 GB/s per direction. One FFT needs 156,551 active cycles each way. Output can take longer while waiting for samples. | Measure sustained DMA throughput, setup time and host completion overhead in both directions. | Medium |

### Reading the timing report

One network cycle is 2 ns. [The core model](fft_core.py) uses
`log2(M) × ceil(M / parallel) × butterfly_cycles` core cycles per block by
default, then rounds up after converting to the network clock.

- [The timing report](run_fft.py) records each network stage from first injection
  to last arrival. An FFT stage spans the first block start through the last
  block finish, including idle gaps. **Stages overlap, so do not sum them.**
- For two FFTs, use `results/fft_pair_timing.csv` for stage spans and
  `results/fft_pair_blocks.csv` for individual compute times (`finish - start`).
  In `results/fft_pair_packets.csv`, `arrived - injected` measures network
  latency and excludes time queued before injection.
- To estimate the impact of one overhead, change only that parameter and
  compare host-to-host cycles. For example, `--compute-cycles 0` removes
  block computation while preserving input barriers and output streaming.
  The difference measures the effect on total time for that workload.

## Replay each topology in OMNeT++

After [building BookSim](#build-and-run), set `OMNETPP_ROOT` to your OMNeT++ 6.1
installation. See the [replay setup guide](fft-replay/README.md) for dependencies.

```bash
export OMNETPP_ROOT=/path/to/omnetpp-6.1
```

From the repository root, run **one** example below and press **Run** in Qtenv.
The launcher builds the replay library automatically. Each example simulates
a 1,024-point FFT and replaces the previous replay data. Close Qtenv before
switching layouts. Omit `--interleaved` to watch block-first delivery.

### Single-router star (`star`)

![Gateway 8 with PCIe Gen3 ×8 and eight direct GTY links](topologies/star.png)

Gateway 8 uses lanes 0–7 for PCIe and lane 8 + i for core i. Each direct
link carries 16 Gb/s per direction. A remote exchange follows the path
source → gateway → destination. Samples owned by the same core stay local.
The simulator selects eight cores automatically. Rebuild BookSim once after
updating. Run the benchmark or launch a short replay from the repository root.

```bash
make -C booksim2/src -j4
.venv/bin/python run_fft.py --n 19 --ffts 2 --topology star --interleaved
.venv/bin/python run_fft.py --n 10 --topology star --interleaved --animation && ./fft-replay/run.sh
```

### Fully connected routers (`full`)

![Fully connected routers showing core IDs, gateway connections and GTY lane counts](topologies/full.png)

```bash
.venv/bin/python run_fft.py --n 10 --topology full --interleaved --animation && ./fft-replay/run.sh
```

### Striped core assignment (`striped`)

![Striped core assignment showing core IDs, gateway connections and GTY lane counts](topologies/striped.png)

```bash
.venv/bin/python run_fft.py --n 10 --topology striped --interleaved --animation && ./fft-replay/run.sh
```

### Four-router ring (`ring`)

![Four-router ring showing core IDs, gateway connections and GTY lane counts](topologies/ring.png)

```bash
.venv/bin/python run_fft.py --n 10 --topology ring --interleaved --animation && ./fft-replay/run.sh
```

### Mixed-width ring (`mixed`)

![Mixed-width ring showing core IDs, gateway connections and GTY lane counts](topologies/mixed.png)

```bash
.venv/bin/python run_fft.py --n 10 --topology mixed --interleaved --animation && ./fft-replay/run.sh
```

### Eight-router hypercube (`cube`)

![Eight-router hypercube showing core IDs, gateway connections and GTY lane counts](topologies/cube.png)

```bash
.venv/bin/python run_fft.py --n 10 --topology cube --interleaved --animation && ./fft-replay/run.sh
```
