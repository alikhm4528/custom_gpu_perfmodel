# Chiplet FFT Performance Model

This project estimates host-to-host execution time for a distributed FFT across 8, 16 or 32 active compute chiplets. It combines a configurable FFT compute model with cycle-level BookSim network timing and a PCIe Gen3 ×8 transfer model.

## Documentation

| Guide | What you can find there |
|---|---|
| [Simulation and source walkthrough](docs/simulation/README.md) | Follow a block from Python through the JSON workload into BookSim and back to the reports |
| [DDR3 and memory settings](docs/memory/README.md) | Configure private memory, calculate transfer time and interpret contention |
| [SRAM and cache](docs/cache/README.md) | Port timing, butterfly access order, hits, misses, prefetching and eviction |
| [Topologies and packet order](docs/topologies/README.md) | Six board diagrams, lane counts and replay commands for every layout |
| [Timing and utilization](docs/performance/README.md) | Read CSV and JSON reports, calculate throughput and identify modeling risks |
| [Benchmark results](docs/benchmarks/README.md) | Compare layouts, active cores, active routers and cache sizes for two 2¹⁹-point FFTs |
| [GPU core area](area_model/README.md) | Estimate 28 nm and 45 nm core area, private memory and 16 Gb/s PCB SerDes footprints |
| [OMNeT++ replay](fft-replay/README.md) | Compile and launch the packet animation |

## Build and run

On Linux, install Python 3.11 or newer, a C++ compiler, Make, Flex, Bison, and the nlohmann/json headers (`nlohmann-json3-dev` on Debian and Ubuntu). Run these commands from the repository root.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install networkx==3.3
make -C booksim2/src -j4
.venv/bin/python run_fft.py --n 10
```

`--n` sets the FFT length to 2ⁿ samples. For even exponents the phases use equal block sizes. For odd exponents `n = 2k - 1`, phase 1 computes 2ᵏ⁻¹ blocks of size 2ᵏ, and phase 2 computes 2ᵏ blocks of size 2ᵏ⁻¹. For example, `--n 19` uses 512 blocks of 1,024 points followed by 1,024 blocks of 512 points.

The default single-pass simulation starts a block when its inputs and compute core are ready. Samples that stay on the same chiplet bypass the network. The default topology models one PCIe gateway, four inner routers, and 16/32 Gb/s GTY links. Use [`--topology dual12`](docs/topologies/README.md#two-routers-with-12-cores-each-dual12) for two inner routers with 12 cores each.

Set [GTY link timing](docs/topologies/README.md#gty-link-timing) with
`--gty-lane-gbps 16 --gty-latency-cycles 25` (defaults). Rebuild BookSim with
`make -C booksim2/src -j4` after updating. PCIe has separate settings.

## Configure a run

```bash
.venv/bin/python run_fft.py --n 11 --parallel 8 --core-mhz 500 --vcs 8
```

- `--parallel` sets concurrent butterflies per core. `--butterfly-cycles` overrides the operation-cost model.
- `--vcs` sets virtual channels per input. Edit `vc_buf_size` in [the BookSim configuration](inputs/booksim_configs/kintex_fft.json) to set the depth in flits per channel.
- `--gateway buffered` selects batch transfers. The default gateway streams samples in both directions.
- `--pcie-efficiency` sets the fraction of PCIe capacity available for payload. The default is 0.85.

The default run uses ideal memory. DDR3 mode includes a
[finite receive buffer](docs/memory/README.md#receive-buffers-and-backpressure)
per core. Use `--rx-buffer-samples 256` for 1 KiB of payload or
`--rx-buffer-samples 0` for unlimited buffering. To simulate two consecutive FFTs on the
eight-core star with private DDR3 and 16 KiB SRAM per core, run

```bash
.venv/bin/python run_fft.py --n 19 --ffts 2 --topology star --interleaved --memory ddr3 --cache-kib 16
```

**BookSim computes cache hits and misses as each core runs.** It then
schedules each transfer against current bus activity. Memory stalls delay
outgoing packets, which can change the timing of other cores.

See `.venv/bin/python run_fft.py --help` for the full option list. The runner prints host-to-host cycles and stage timings and writes CSV reports in `results/`. For a router-by-router animation, pass `--animation` and follow the [OMNeT++ replay guide](fft-replay/README.md).

## Tests

```bash
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest -q tests
```

The tests cover FFT compute timing, packet dependencies, routing, cache behavior, memory stalls and utilization. Build BookSim before running the simulation tests.

This work builds on [RapidChiplet](https://github.com/spcl/rapidchiplet) and [BookSim2](https://github.com/booksim/booksim2).
