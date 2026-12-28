# Chiplet FFT Performance Model

This project estimates host-to-host execution time for a distributed FFT across 32 compute chiplets. It combines a configurable FFT compute model with cycle-level BookSim network timing and a PCIe Gen3 ×8 transfer model.

## Build and run

On Linux, install Python 3.11 or newer, a C++ compiler, Make, Flex, Bison, and the nlohmann/json headers (`nlohmann-json3-dev` on Debian and Ubuntu). Run these commands from the repository root.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install networkx==3.3
make -C booksim2/src -j4
.venv/bin/python run_fft.py --n 10
```

`--n` sets the FFT length to 2ⁿ samples. For even exponents the phases use equal block sizes. For odd exponents `n = 2k - 1`, phase 1 computes 2ᵏ⁻¹ blocks of size 2ᵏ, and phase 2 computes 2ᵏ blocks of size 2ᵏ⁻¹. For example, `--n 19` uses 512 blocks of 1,024 points followed by 1,024 blocks of 512 points.

The default single-pass simulation starts a block when its inputs and compute core are ready. Samples that stay on the same chiplet bypass the network. The topology models one PCIe gateway, four inner routers, and 16/32 Gb/s GTY links.

## Configure a run

```bash
.venv/bin/python run_fft.py --n 11 --parallel 8 --core-mhz 500 --vcs 8
```

- `--parallel` sets concurrent butterflies per core. `--butterfly-cycles` overrides the operation-cost model.
- `--vcs` sets virtual channels per input. Edit `vc_buf_size` in [the BookSim configuration](inputs/booksim_configs/kintex_fft.json) to set the depth in flits per channel.
- `--gateway buffered` selects batch transfers. The default gateway streams samples in both directions.
- `--pcie-efficiency` sets the fraction of PCIe capacity available for payload. The default is 0.85.

See `run_fft.py --help` for the full option list. The runner prints host-to-host cycles and stage timings and writes CSV reports in `results/`. For a router-by-router animation, pass `--animation` and follow the [OMNeT++ replay guide](fft-replay/README.md).

## Tests

```bash
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest -q tests
```

The tests cover FFT compute timing, packet dependencies, and the single-pass BookSim scheduler. Build BookSim before running the simulation tests.

This work builds on [RapidChiplet](https://github.com/spcl/rapidchiplet) and [BookSim2](https://github.com/booksim/booksim2).
