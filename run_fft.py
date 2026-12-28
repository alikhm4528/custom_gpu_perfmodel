"""Simulate a power-of-two FFT on 32 Kintex-connected cores."""
import argparse
from array import array
from contextlib import chdir
import shutil
import csv
import json
from fractions import Fraction
from math import ceil
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import mean

from fft_core import Core
from generate_fft_packets import generate_packets

ROOT = Path(__file__).resolve().parent
SRC = Path("booksim2/src")
DESIGN = Path("inputs/designs/kintex_fft.json")
SIZE = 32
TOTAL = SIZE * SIZE
FINAL = TOTAL + SIZE * (SIZE - 1)


def setup(run):
    for folder in ("rc_configs", "rc_topologies", "rc_routing_tables", "rc_traces", "rc_traffics"):
        (run / SRC / folder).mkdir(parents=True)
    (run / "results").mkdir()
    (run / "inputs").symlink_to(ROOT / "inputs")
    (run / SRC / "booksim").symlink_to(ROOT / SRC / "booksim")


def prepare(run, vcs=None):
    setup(run)
    design_path = DESIGN
    if SIZE != 32:
        # Keep the original trace and design available for replay.
        design = json.loads((ROOT / DESIGN).read_text())
        design["trace"] = "jobs.json"
        design_path = Path("design.json")
        (run / design_path).write_text(json.dumps(design))
        with (run / "jobs.json").open("w") as stream:
            stream.write("[")
            for packet in generate_packets(M=SIZE, P=32):
                if packet["id"]:
                    stream.write(",")
                json.dump(packet, stream)
            stream.write("]")
    subprocess.run([sys.executable, "-B", ROOT / "rapidchiplet.py", "-df", design_path,
                    "-rf", "baseline", "-bs"], cwd=run, check=True)
    source = SRC / "rc_traces/kintex_fft.json"
    trace = json.loads((run / source).read_text())
    expected = [(32, (i // SIZE) % 32) for i in range(TOTAL)]
    expected.extend((i % 32, j % 32) for i, j in exchange_pairs())
    expected.extend(((i // SIZE) % 32, 32) for i in range(TOTAL))
    if len(trace) != len(expected) or any(
        p["id"] != i or p["num_flits"] != 1 or (p["src"], p["dst"]) != expected[i]
        for i, p in enumerate(trace)
    ):
        raise ValueError("Requires a block-first, cyclic, one-flit FFT trace")
    config = (run / SRC / "rc_configs/kintex_fft.conf").read_text()
    if vcs is not None:
        config, count = re.subn(r"(?m)^num_vcs *= *[0-9]+;", f"num_vcs = {vcs};", config)
        if count != 1:
            raise ValueError("Missing or duplicate num_vcs")
    (run / "watchlist").write_text("".join(f"{i}\n" for i in range(len(trace) + 1)))
    (run / "run.conf").write_text(config.replace(str(source), "timed.json") +
                                  "\nwatch_file = watchlist;\nwatch_out = events;\n")
    return trace


def exchange_pairs():
    for block in range(SIZE):
        for target in range(SIZE):
            if block % 32 != target % 32:
                yield block, target


def stage_outputs(trace, arrivals, delay):
    free = [0] * 32

    def execute(ready):
        outputs = []
        for block, available in enumerate(ready):
            owner = block % 32
            finish = max(free[owner], available) + delay
            free[owner] = finish
            outputs.append(finish)
        return outputs

    inputs = [max(arrivals[i] for i in range(start, start + SIZE))
              for start in range(0, TOTAL, SIZE)]
    first = execute(inputs)
    ready = [max(first[target % 32::32]) + target for target in range(SIZE)]
    for pid, (_, target) in enumerate(exchange_pairs(), TOTAL):
        ready[target] = max(ready[target], arrivals[pid])
    return first, execute(ready)


def schedule(trace, arrivals, delay):
    first, second = stage_outputs(trace, arrivals, delay)
    changed = False
    for pid, (block, target) in enumerate(exchange_pairs(), TOTAL):
        p = trace[pid]
        cycle = first[block] + target
        changed |= p["cycle"] != cycle
        p["cycle"] = cycle
    for p in trace[FINAL:]:
        cycle = second[(p["id"] - FINAL) // SIZE] + (p["id"] - FINAL) % SIZE
        changed |= p["cycle"] != cycle
        p["cycle"] = cycle
    return changed


def fft_dimensions(n):
    return 1 << ((n + 1) // 2), 1 << (n // 2)


def compact_run(run, delay, period, vcs, selected, results=ROOT / "results", animation=False,
                n=10, second_delay=None):
    """Export only the network and a small workload descriptor, then run once."""
    import booksim_wrapper as wrapper
    import helpers

    first_size, second_size = fft_dimensions(n)
    if second_delay is None:
        second_delay = delay
    period = Fraction(period)
    with chdir(run):
        design = helpers.read_json(DESIGN)
        name = design["design_name"]
        inputs = dict(design=design, validate=True, verbose=False)
        helpers.read_required_inputs(inputs, ["booksim_config"])
        config = inputs["booksim_config"]
        config.update(fft_workload=1, num_vcs=vcs)
        ports = wrapper.export_booksim_topology(inputs, {}, name)
        wrapper.export_routing_table(inputs, {}, ports, name)
        wrapper.export_booksim_config(inputs, name, 1.0)
        spec = dict(first_size=first_size, second_size=second_size, first_delay=delay,
                    second_delay=second_delay, period_num=period.numerator,
                    period_den=period.denominator, animation=animation)
        (SRC / "rc_traces" / f"{name}.json").write_text(json.dumps(spec))
    cycles = run_booksim(run, SRC / "rc_configs" / f"{name}.conf")
    samples = first_size * second_size
    count = 3 * samples - samples // 32
    arrivals = array("q", [-1]) * count
    injected = array("q", [-1]) * count
    with (run / "packets.csv").open() as stream:
        rows = csv.reader(stream)
        next(rows)
        for row in rows:
            pid, start, end = map(int, row)
            if not 0 <= pid < count or arrivals[pid] != -1 or not 0 <= start <= end:
                raise RuntimeError("Invalid packet timing")
            injected[pid], arrivals[pid] = start, end
    if -1 in arrivals:
        raise RuntimeError("Incomplete FFT simulation")
    outputs = [[None] * second_size, [None] * first_size]
    delays = (delay, second_delay)
    with (run / "blocks.csv").open() as stream:
        rows = csv.reader(stream)
        next(rows)
        for row in rows:
            phase, block, owner, start, finish = map(int, row)
            if (phase not in (1, 2) or not 0 <= block < len(outputs[phase - 1])
                    or outputs[phase - 1][block] is not None or owner != block % 32
                    or finish - start != delays[phase - 1]):
                raise RuntimeError("Invalid FFT block timing")
            outputs[phase - 1][block] = finish
    if any(None in stage for stage in outputs):
        raise RuntimeError("Incomplete block timings")
    print(f"Packet {selected} injected {injected[selected]} | arrived {arrivals[selected]}")
    print(f"Mean packet latency: {(sum(arrivals) - sum(injected)) / count:.2f} cycles")
    (run / "packets.csv").replace(results / "fft_packets_compact.csv")
    (run / "blocks.csv").replace(results / "fft_blocks.csv")
    if animation:
        replay_csv = run / "replay.csv"
        shutil.copyfile(replay_csv, run / "full_packets.csv")
        (run / "full_packets.csv").replace(results / "fft_packets.csv")
        publish_replay(replay_csv, run / "departures.txt")
    return cycles, arrivals, injected, outputs


def run_booksim(run, config):
    result = subprocess.run([SRC / "booksim", config], cwd=run,
                            stdout=subprocess.PIPE, text=True)
    # This BookSim build returns 255 on successful trace runs.
    match = re.search(r"Total cycles until trace completion = (\d+)", result.stdout)
    if not match or result.returncode not in (0, 255):
        raise RuntimeError(result.stdout[-1000:])
    return int(match[1])


def simulate(run, delay, period=0, vcs=None):
    trace = prepare(run, vcs)
    if any(p["cycle"] for p in trace[:TOTAL]):
        raise ValueError("Use the unpaced input trace so PCIe timing is applied only once")
    # Release each sample on the first clock edge after all four bytes arrive.
    for index, packet in enumerate(trace[:TOTAL], 1):
        packet["cycle"] = ceil(index * period)
    events = run / "events"
    for _ in range(32):
        (run / "timed.json").write_text(json.dumps(trace))
        events.unlink(missing_ok=True)
        cycles = run_booksim(run, "run.conf")
        with events.open() as log:
            arrivals = {int(line.split()[6]): int(line.split()[0])
                        for line in log if "Retiring packet " in line}
        if set(arrivals) != set(range(len(trace))):
            raise RuntimeError("Incomplete trace")
        if not schedule(trace, arrivals, delay):
            return cycles, trace, arrivals
    raise RuntimeError("Packet timing did not converge")


def publish_replay(packets, departures):
    replay = ROOT / "fft-replay"
    packets.replace(replay / "fft_packets.csv")
    departures.replace(replay / "departures.txt")
    print(f"OMNeT++ replay saved in {replay}")


def export(run, trace, arrivals, selected, animation=False):
    departures = {}
    injected, paths, flits = {}, {}, {}
    with (run / "events").open() as log:
        for line in log:
            if "Injecting flit " in line:
                injected[int(line.split()[6])] = int(line.split()[0])
            elif "Received flit " in line and "/router_" in line:
                cycle, router, message = line.split(" | ")
                fid = int(message.split()[2])
                paths.setdefault(fid, []).append(f"{router.split('_')[-1]}@{cycle}")
            elif animation and "Sending flit " in line and "/router_" in line:
                cycle, router, message = line.split(" | ")
                departures.setdefault(int(message.split()[2]), []).append(cycle)
            elif "Ejecting flit " in line:
                fields = line.split()
                flits[int(fields[8].rstrip(")"))] = int(fields[6])
    output = ROOT / "results/fft_packets.csv"
    latencies = []
    with (run / "packets.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["packet", "phase", "source", "destination", "injected", "router@cycle",
                         "arrived", "latency_cycles"])
        for p in trace:
            pid = p["id"]
            fid = flits[pid]
            phase = "input" if pid < TOTAL else "exchange" if pid < FINAL else "output"
            route = " -> ".join(paths[fid])
            latency = arrivals[pid] - injected[fid]
            latencies.append(latency)
            writer.writerow([pid, phase, p["src"], p["dst"], injected[fid], route, arrivals[pid], latency])
            if pid == selected:
                print(f"Packet {pid} ({phase}) injected {injected[fid]} | {route} | arrived {arrivals[pid]}")
    if animation:
        with (run / "departures.txt").open("w") as stream:
            for pid in range(len(trace)):
                fid = flits[pid]
                if len(departures[fid]) != len(paths[fid]):
                    raise RuntimeError("Missing router departure")
                print(pid, *departures[fid], file=stream)
        shutil.copyfile(run / "packets.csv", run / "replay.csv")
        publish_replay(run / "replay.csv", run / "departures.txt")
    (run / "packets.csv").replace(output)
    print(f"Packet latency (min/mean/max): {min(latencies)}/{mean(latencies):.2f}/{max(latencies)} cycles")
    print(output)
    return {pid: injected[fid] for pid, fid in flits.items()}


def pcie_parameters(efficiency):
    design = json.loads((ROOT / DESIGN).read_text())
    host = json.loads((ROOT / design["chiplets"]).read_text())["pcie_gateway"]["host"]
    if host["pcie_gen"] != 3:
        raise ValueError("Expected PCIe Gen3")
    clock = design["clock_mhz"]
    lanes = len(host["lanes"])
    # Four payload bytes per complex sample, without GTY padding.
    bandwidth = lanes * 985 * Fraction(str(efficiency))
    return clock, lanes, 4 * clock / bandwidth


def return_transfer(received, period, streaming):
    """Serialize results in arrival order, preserving fractional PCIe cycles."""
    if not streaming:
        start = max(received)
        return start, start + ceil(len(received) * period)
    free = 0
    for arrival in sorted(received):
        free = max(free, arrival) + period
    return min(received), ceil(free)


def report(run, outputs, arrivals, injected, delays, period, clock, streaming):
    total = len(outputs[0]) * len(outputs[1])
    final = 2 * total - total // 32
    transfer = ceil(total * period)
    offset = 0 if streaming else transfer
    first, second = outputs
    rows = []

    def span(name, start, end):
        rows.append((name, start, end, end - start))

    def network(name, ids):
        span(name, offset + min(injected[i] for i in ids),
             offset + max(arrivals[i] for i in ids))

    def compute(name, outputs, delay):
        # Result streaming is counted in the network phase.
        span(name, offset + min(outputs) - delay, offset + max(outputs))

    span("Host to gateway", 0, transfer)
    network("Input distribution", range(total))
    compute("FFT stage 1", first, delays[0])
    network("Exchange", range(total, final))
    compute("FFT stage 2", second, delays[1])
    network("Output collection", range(final, final + total))
    received = [offset + arrivals[i] for i in range(final, final + total)]
    start, finished = return_transfer(received, period, streaming)
    span("Gateway to host", start, finished)
    span("Host to host", 0, finished)
    print(f"PCIe active time per direction: {transfer} cycles at full utilization")
    print("Overlapping elapsed spans in host cycles")
    with (run / "timing.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["stage", "start", "end", "elapsed_cycles"])
        writer.writerows(rows)
    filename = "fft_timing.csv" if streaming else "fft_timing_buffered.csv"
    (run / "timing.csv").replace(ROOT / "results" / filename)
    for name, start, end, elapsed in rows:
        print(f"{name:22} {start:5} -> {end:5}   {elapsed:5} cycles")
    print(f"End to end: {finished / clock:.3f} us at {clock} MHz")



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("compact", "legacy"), default="compact",
                        help="Single-pass block scheduling or iterative full trace")
    parser.add_argument("--animation", action="store_true",
                        help="Record router hops for OMNeT++ replay")
    parser.add_argument("--packet", type=int, default=0)
    size_options = parser.add_mutually_exclusive_group()
    size_options.add_argument("--n", type=int, help="FFT size exponent (2^n samples, default 10)")
    size_options.add_argument("--M", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--vcs", type=int, default=8)
    parser.add_argument("--core-mhz", type=float, default=500)
    parser.add_argument("--parallel", type=int, default=Core.parallel, help="Concurrent butterflies per core")
    parser.add_argument("--real-mults", type=int, default=4)
    parser.add_argument("--real-adds", type=int, default=3, help="Real adds/subtracts per butterfly")
    parser.add_argument("--mul-cycles", type=int, default=1)
    parser.add_argument("--add-cycles", type=int, default=1)
    parser.add_argument("--butterflies-per-stage", type=int, help="Work per FFT level (default M)")
    parser.add_argument("--butterfly-cycles", type=int, help="Override the calculated butterfly cost")
    parser.add_argument("--compute-cycles", type=int, help="Override whole block delay in network cycles")
    parser.add_argument("--pcie-efficiency", type=float, default=0.85)
    parser.add_argument("--gateway", choices=("streaming", "buffered"), default="streaming")
    args = parser.parse_args()
    if not 0 < args.pcie_efficiency <= 1:
        parser.error("PCIe efficiency must be in (0, 1]")
    n = 10 if args.n is None else args.n
    if args.M is not None:
        if args.M < 32 or args.M & (args.M - 1):
            parser.error("M must be a power of two >= 32")
        n = 2 * (args.M.bit_length() - 1)
    if not 10 <= n <= 28 or args.vcs < 1:
        parser.error("Use an FFT exponent from 10 to 28 and a positive VC count")
    if args.mode == "legacy" and n % 2:
        parser.error("Use compact mode for unequal phase block lengths")
    SIZE, second_size = fft_dimensions(n)
    TOTAL = SIZE * second_size
    FINAL = 2 * TOTAL - TOTAL // 32
    if not 0 <= args.packet < FINAL + TOTAL:
        parser.error(f"Packet must be in 0..{FINAL + TOTAL - 1}")
    clock, lanes, period = pcie_parameters(args.pcie_efficiency)
    try:
        core = Core(mhz=args.core_mhz, parallel=args.parallel, real_mults=args.real_mults,
                    real_adds=args.real_adds, mul_cycles=args.mul_cycles, add_cycles=args.add_cycles,
                    butterfly_cycles=args.butterfly_cycles, butterflies_per_stage=args.butterflies_per_stage)
        phase_costs = [core.block(size, clock) for size in (SIZE, second_size)]
    except ValueError as error:
        parser.error(str(error))
    if args.compute_cycles is not None:
        if args.compute_cycles < 0:
            parser.error("Block delay cannot be negative")
        delays = (args.compute_cycles, args.compute_cycles)
        print(f"Manual override: {args.compute_cycles} network cycles per block")
    else:
        delays = tuple(cost[2] for cost in phase_costs)
        for phase, (size, blocks, cost) in enumerate(
                zip((SIZE, second_size), (second_size, SIZE), phase_costs), 1):
            operations, core_cycles, network_cycles = cost
            print(f"Phase {phase}: {blocks} x {size}-point blocks, {operations} butterflies per block, "
                  f"{core_cycles} core cycles at {core.mhz:g} MHz = {network_cycles} network cycles")
    with tempfile.TemporaryDirectory(dir=ROOT / "results") as folder:
        run = Path(folder)
        streaming = args.gateway == "streaming"
        print(f"{TOTAL} samples, {args.vcs} VCs per input")
        print(f"{args.gateway} gateway, PCIe Gen3 x{lanes}, {args.pcie_efficiency:.1%} efficiency")
        pacing = period if streaming else 0
        if args.mode == "legacy":
            cycles, trace, arrivals = simulate(run, delays[0], pacing, args.vcs)
            injected = export(run, trace, arrivals, args.packet, args.animation)
            outputs = stage_outputs(trace, arrivals, delays[0])
            last = max(arrivals.values())
        else:
            setup(run)
            cycles, arrivals, injected, outputs = compact_run(
                run, delays[0], pacing, args.vcs, args.packet, animation=args.animation,
                n=n, second_delay=delays[1])
            last = max(arrivals)
        print(f"BookSim completion: {cycles} cycles | last arrival: {last}")
        report(run, outputs, arrivals, injected, delays, period, clock, streaming)
