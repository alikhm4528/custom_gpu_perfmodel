# Timing, overhead and utilization

[Project README](../../README.md) · Run commands from the repository root.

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

## Utilization and compute performance

Rebuild with `make -C booksim2/src -j4` after updating BookSim. Each run prints
a report and writes three files under `results/`. Two consecutive FFTs use
the prefix `fft_pair_` instead of `fft_`. Core and link utilization use the complete
host-to-host interval, including startup and drain.

| Output | Measurement |
|---|---|
| `fft_cores.csv` | Per-core block counts and busy cycles. Only arithmetic counts as busy. With DDR3 enabled, subtract in-block memory stalls from the block duration. Waiting and output streaming alone count as idle. The average includes enabled cores only. |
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

### Worked example for the eight-core star

With ideal memory and interleaved input, two 2¹⁹-point FFTs complete in
2,308,904 network cycles at 500 MHz. A single FFT has 512 × 1,024 × 10
first-phase butterflies and 1,024 × 512 × 9 second-phase butterflies under
the default operation model.

| Quantity | Calculation | Result |
|---|---|---:|
| Ideal rate | 8 cores × 8 parallel × 0.5 GHz × 7 operations / 7 cycles | 32.000 GFLOP/s equivalent |
| Operations | 2 × (5,242,880 + 4,718,592) × 7 | 139,460,608 |
| Host time | 2,308,904 × 2 ns | 4.617808 ms |
| Achieved rate | 139,460,608 / 0.004617808 / 10⁹ | 30.201 GFLOP/s equivalent |
| Percent of ideal | 100 × achieved / ideal | 94.38% |

One FFT alone takes 1,219,211 cycles in this configuration and achieves
28.596 GFLOP/s equivalent. The two-FFT run overlaps communication across
transforms. Compare runs with the same `--ffts` value.

### Where to find the data

| File under `results/` | How to use it |
|---|---|
| `fft_timing.csv` or `fft_timing_buffered.csv` | Single FFT stage spans for the selected gateway mode |
| `fft_pair_timing.csv` | Per-transform stage spans on a shared timeline |
| `fft_blocks.csv` or `fft_pair_blocks.csv` | Compact scheduler block starts and finishes by physical core |
| `fft_packets_compact.csv` or `fft_pair_packets.csv` | Packet injection and retirement times |
| `fft_packets.csv` | Detailed packet paths exported by legacy mode or compact animation |
| `fft_memory.csv` or `fft_pair_memory.csv` | [DDR and SRAM counters](../memory/README.md#memory-reports) for DDR3 runs |

A later run can overwrite files with the same name. The memory CSV is
written only in DDR3 mode. Check the current performance JSON for a
`memory` section before associating an existing memory CSV with a run.

## Latency, overhead and model accuracy

**Start with packet packing and gateway buffering.** On `full`, changing only
input order reduced simulated two-FFT time by 61.1%. The hardware must sustain
that order for the predicted benefit to hold.

The table uses the [2¹⁹-point benchmark](../benchmarks/README.md). **High** means an assumption
could change the bottleneck or topology ranking. **Medium** means the model
includes the main delay but needs hardware calibration. These priorities
reflect how much uncertainty each assumption adds to the estimate.

| System component | How the simulator estimates latency and overhead | What to verify or improve | Priority |
|---|---|---|---|
| Packet format | Each 32-bit complex sample occupies one 128-bit flit. Sample data uses 25% of the transmitted bits. | Measure header and framing costs. Test how many samples for the same destination fit in a flit. | High |
| Gateway and input distribution | PCIe releases samples as they arrive. The gateway can inject one flit per network cycle. Interleaving assumes the host supplies samples in the requested order. | Include host reordering time, finite gateway queues and backpressure into PCIe. | High |
| Routers and contention | BookSim models virtual-channel allocation, switch allocation and traversal at one cycle each, plus contention and credit stalls. Input buffers are finite. Output queues have no configured limit. | Match FPGA output FIFO depths, arbitration and credit return timing. Check stalls under burst traffic. | High |
| Local SRAM and exchange | With 32 cores, each FFT sends 507,904 samples between cores. The other 16,384 stay local. Local transfers bypass the network. DDR3 mode includes local stores and cache access. | Calibrate receive depth, partial-write policy, port timing and bank conflicts. | High |
| FFT phases 1 and 2 | A block waits for every input and a free core. Compute costs 8,960 and 4,032 cycles per block respectively. Results become available one sample per network cycle after compute. | Compare butterfly count, pipeline overlap and output rate against the implemented core. | Medium |
| GTY links | A 128-bit flit takes 4 cycles at 16 Gb/s or 2 at 32 Gb/s. The [base delay](../topologies/README.md#gty-link-timing) includes the first beat and both PHYs (25 cycles by default). | Measure usable line rate, transceiver delay, lane alignment and clock crossings. | Medium |
| PCIe input and output | Gen3 ×8 at 85% efficiency gives 6.698 GB/s per direction. One FFT needs 156,551 active cycles each way. Output can take longer while waiting for samples. | Measure sustained DMA throughput, setup time and host completion overhead in both directions. | Medium |

### Reading the timing report

One network cycle is 2 ns. [The core model](../../fft_core.py) uses
`log2(M) × ceil(M / parallel) × butterfly_cycles` core cycles per block by
default, then rounds up after converting to the network clock.

- [The timing report](../../run_fft.py) records each network stage from first injection
  to last arrival. An FFT stage spans the first block start through the last
  block finish, including idle gaps. **Stages overlap, so do not sum them.**
- For two FFTs, use `results/fft_pair_timing.csv` for stage spans and
  `results/fft_pair_blocks.csv` for block durations (`finish - start`), including in-block stalls.
  In `results/fft_pair_packets.csv`, `arrived - injected` measures network
  latency and excludes time queued before injection.
- To estimate the impact of one overhead, change only that parameter and
  compare host-to-host cycles. For example, `--compute-cycles 0` removes
  block computation while preserving input barriers and output streaming.
  The difference measures the effect on total time for that workload.
