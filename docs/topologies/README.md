# Router layouts and input order

[Project README](../../README.md) · Run commands from the repository root.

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
| `dual12` | 2 | 12 × one lane | Two lanes to gateway and two to peer | 16 |
| `star` | 0 | 8 × one lane directly on the gateway | Gateway routes all exchanges | 16 on gateway |

The gateway reserves eight lanes for PCIe. On `star`, the other eight lanes
connect directly to cores 0–7. On `dual12`, four gateway lanes are unused.
The remaining layouts divide all eight equally among
the inner routers. Each GTY lane defaults to 16 Gb/s per direction. The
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

## GTY link timing

```bash
make -C booksim2/src -j4
.venv/bin/python run_fft.py --n 10 --topology dual12 --interleaved --memory ddr3 --gty-lane-gbps 25 --gty-latency-cycles 30
```

- `--gty-lane-gbps` (alias `--gty-gbps`) sets the usable rate per lane in each
  direction. The default is 16 Gb/s. A two-lane connection doubles the rate.
- `--gty-latency-cycles` sets the one-way base delay per hop including both
  PHYs and the first serialization beat. The default is 25 network cycles
  (12 + 1 + 12), or 50 ns at 500 MHz. Credits use this same base delay.

These options apply to all GTY hops in compact and legacy mode. PCIe,
router pipelines and lane counts stay unchanged. The performance JSON
records both settings. The topology diagrams show the default rates.

For a 128-bit flit at 500 MHz the launch interval in cycles is
`max(1, 64 / (lanes × lane_gbps))`. A router output can launch at most
one flit per cycle. At 25 Gb/s on one lane, a busy link alternates
between two- and three-cycle gaps to average 2.56 cycles per flit.
BookSim uses the rounded-up interval for individual flit traversal.
Data delay is `base + ceil(interval) − 1`. At default settings a flit
takes 28 cycles on one lane and 26 cycles on two, excluding router work.

## Replay each topology in OMNeT++

After [building BookSim](../../README.md#build-and-run), set `OMNETPP_ROOT` to your OMNeT++ 6.1
installation. See the [replay setup guide](../../fft-replay/README.md) for dependencies.

```bash
export OMNETPP_ROOT=/path/to/omnetpp-6.1
```

From the repository root, run **one** example below and press **Run** in Qtenv.
The launcher builds the replay library automatically. Each example simulates
a 1,024-point FFT and replaces the previous replay data. Close Qtenv before
switching layouts. Omit `--interleaved` to watch block-first delivery.

### Single-router star (`star`)

![Gateway 8 with PCIe Gen3 ×8 and eight direct GTY links](../../topologies/star.png)

Gateway 8 uses lanes 0–7 for PCIe and lane 8 + i for core i. Each direct
link defaults to 16 Gb/s per direction. A remote exchange follows the path
source → gateway → destination. Samples owned by the same core stay local.
The simulator selects eight cores automatically. Rebuild BookSim once after
updating. Run the benchmark or launch a short replay from the repository root.

```bash
make -C booksim2/src -j4
.venv/bin/python run_fft.py --n 19 --ffts 2 --topology star --interleaved
.venv/bin/python run_fft.py --n 10 --topology star --interleaved --animation && ./fft-replay/run.sh
```

### Two routers with 12 cores each (`dual12`)

![Two 12-core banks connected by a direct link](../../topologies/dual12.svg)

Gateway 24 connects to router 25 (cores 0–11) and router 26 (cores 12–23).
Cross-bank exchanges use the direct router link. Each phase assigns block
`b` to core `b % 24`. For 2¹⁹ points, each core receives 21 or 22 blocks in
phase one and 42 or 43 in phase two. Interleaving skips absent blocks in the
last group. The existing `--topology full --active-routers 2` still uses 16 cores.

```bash
.venv/bin/python run_fft.py --n 19 --ffts 2 --topology dual12 --interleaved --memory ddr3 --cache-kib 16
.venv/bin/python run_fft.py --n 10 --topology dual12 --interleaved --animation && ./fft-replay/run.sh
```

### Fully connected routers (`full`)

![Fully connected routers showing core IDs, gateway connections and GTY lane counts](../../topologies/full.png)

```bash
.venv/bin/python run_fft.py --n 10 --topology full --interleaved --animation && ./fft-replay/run.sh
```

### Striped core assignment (`striped`)

![Striped core assignment showing core IDs, gateway connections and GTY lane counts](../../topologies/striped.png)

```bash
.venv/bin/python run_fft.py --n 10 --topology striped --interleaved --animation && ./fft-replay/run.sh
```

### Four-router ring (`ring`)

![Four-router ring showing core IDs, gateway connections and GTY lane counts](../../topologies/ring.png)

```bash
.venv/bin/python run_fft.py --n 10 --topology ring --interleaved --animation && ./fft-replay/run.sh
```

### Mixed-width ring (`mixed`)

![Mixed-width ring showing core IDs, gateway connections and GTY lane counts](../../topologies/mixed.png)

```bash
.venv/bin/python run_fft.py --n 10 --topology mixed --interleaved --animation && ./fft-replay/run.sh
```

### Eight-router hypercube (`cube`)

![Eight-router hypercube showing core IDs, gateway connections and GTY lane counts](../../topologies/cube.png)

```bash
.venv/bin/python run_fft.py --n 10 --topology cube --interleaved --animation && ./fft-replay/run.sh
```
