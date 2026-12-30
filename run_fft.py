"""Simulate a power-of-two FFT on Kintex-connected cores."""
import argparse
from array import array
from contextlib import chdir
import shutil
import csv
import json
import heapq
from fractions import Fraction
from math import ceil, isfinite
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import mean

from fft_core import Core
from fft_memory import Memory, report_memory
from fft_utilization import report_utilization
from generate_kintex_topology import LANE_GBPS, TOPOLOGIES, configure_fabric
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


def prepare(run, vcs=None, gty=None):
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
    if gty:
        config += "".join(f"{key} = {value};\n" for key, value in gty.items())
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


def check_two_router_paths(routes):
    """Keep board IDs fixed and reject any route through the disabled fabric."""
    endpoints = set(range(16)) | {32}
    enabled = {("chiplet", i) for i in endpoints | {33, 34}}
    for src in endpoints:
        for dst in endpoints:
            node, target = ("chiplet", src), ("chiplet", dst)
            seen = set()
            while node != target:
                if node not in enabled or node in seen:
                    raise ValueError(f"Invalid two-router path from {src} to {dst}")
                seen.add(node)
                node = routes["table"][node][target]


def output_base(width, height, cores):
    """Count ingress and remote exchanges, including uneven final groups."""
    local = sum(len(range(i, width, cores)) * len(range(i, height, cores))
                for i in range(cores))
    return 2 * width * height - local


def resolve_cores(topology, active_cores, active_routers):
    if topology == "dual12":
        if active_cores not in (None, 24) or active_routers not in (None, 2):
            raise ValueError("dual12 uses 24 cores on two inner routers")
        return 24
    if active_cores == 24:
        raise ValueError("Use --topology dual12 for 24 cores")
    if topology == "star":
        if active_routers is not None or active_cores not in (None, 8):
            raise ValueError("Star uses eight cores and no inner routers")
        return 8
    if active_cores == 8:
        raise ValueError("Use --topology star for eight cores")
    if active_routers == 2:
        if topology != "full" or active_cores not in (None, 16):
            raise ValueError("Two routers require full topology and 16 active cores")
        return 16
    return 32 if active_cores is None else active_cores


def compact_run(run, delay, period, vcs, selected, results=ROOT / "results", animation=False,
                n=10, second_delay=None, transforms=1, buffered=False,
                topology="full", interleaved=False, active_cores=None, active_routers=None,
                memory=None, gty=None):
    """Export only the network and a small workload descriptor, then run once."""
    import booksim_wrapper as wrapper
    import helpers

    active_cores = resolve_cores(topology, active_cores, active_routers)
    first_size, second_size = fft_dimensions(n)
    if second_delay is None:
        second_delay = delay
    period = Fraction(period)
    with chdir(run):
        design = helpers.read_json(DESIGN)
        # The first round-robin slots distribute work evenly across routers.
        order = configure_fabric(design, topology)
        gateway = len(order)
        if topology == "full" and active_routers == 2:
            order = [node for node in order if node < 16]
        order = order[:active_cores]
        active_nodes = sorted(order)
        name = design["design_name"]
        inputs = dict(design=design, validate=True, verbose=False)
        helpers.read_required_inputs(inputs, ["booksim_config"])
        config = inputs["booksim_config"]
        config.update(fft_workload=1, num_vcs=vcs, link_rates_file=design["topology"])
        if gty:
            config.update(gty)
        ports = wrapper.export_booksim_topology(inputs, {}, name)
        wrapper.export_routing_table(inputs, {}, ports, name)
        if topology == "full" and active_routers == 2:
            check_two_router_paths(inputs["routing_table"])
        wrapper.export_booksim_config(inputs, name, 1.0)
        spec = dict(gateway=gateway, first_size=first_size, second_size=second_size, first_delay=delay,
                    second_delay=second_delay, period_num=period.numerator,
                    period_den=period.denominator, animation=animation,
                    transforms=transforms, buffered=buffered, active_nodes=active_nodes)
        if memory:
            spec["memory"] = memory
        if interleaved:
            spec["ingress_order"] = [active_nodes.index(node) for node in order]
        (SRC / "rc_traces" / f"{name}.json").write_text(json.dumps(spec))
    cycles = run_booksim(run, SRC / "rc_configs" / f"{name}.conf")
    samples = first_size * second_size
    count = transforms * (samples + output_base(first_size, second_size, active_cores))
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
    frames = [[[None] * second_size, [None] * first_size] for _ in range(transforms)]
    delays = (delay, second_delay)
    counters = [[0, 0, 0] for _ in range(gateway)]
    starts = [[None, None] for _ in range(transforms)]
    stalls = {i: 0 for i in active_nodes}
    with (run / "blocks.csv").open() as stream:
        rows = csv.reader(stream)
        next(rows)
        for row in rows:
            frame = int(row.pop(0)) if transforms > 1 else 1
            if not 1 <= frame <= transforms:
                raise RuntimeError("Invalid FFT index")
            outputs = frames[frame - 1]
            phase, block, owner, start, finish = map(int, row)
            if (phase not in (1, 2) or not 0 <= block < len(outputs[phase - 1])
                    or outputs[phase - 1][block] is not None or owner != active_nodes[block % active_cores]
                    or finish - start < delays[phase - 1]
                    or (not memory and finish - start != delays[phase - 1])):
                raise RuntimeError("Invalid FFT block timing")
            outputs[phase - 1][block] = finish
            counters[owner][phase - 1] += 1
            arithmetic = delays[phase - 1]
            counters[owner][2] += arithmetic
            if memory:
                stalls[owner] += finish - start - arithmetic
                old = starts[frame - 1][phase - 1]
                starts[frame - 1][phase - 1] = start if old is None else min(start, old)
    if memory:
        rx_path = run / "receivers.json"
        if not rx_path.is_file():
            raise RuntimeError("Missing receive counters. Rebuild with make -C booksim2/src -j4")
        receivers = json.loads(rx_path.read_text())
        if [r["core"] for r in receivers] != active_nodes:
            raise RuntimeError("Receive counters do not match active nodes")
        for receiver in receivers:
            if receiver["sram_stall_cycles"] + receiver["dram_stall_cycles"] != stalls[receiver["core"]]:
                raise RuntimeError("Memory counters disagree with block timings")
        record = dict(settings=memory["settings"], cycles_per_byte=memory["cycles_per_byte"],
                      starts=starts, cores=receivers)
        (run / "memory_stats.json").write_text(json.dumps(record))
    (run / "core_activity.json").write_text(json.dumps(counters))
    if any(None in stage for frame in frames for stage in frame):
        raise RuntimeError("Incomplete block timings")
    print(f"Packet {selected} injected {injected[selected]} | arrived {arrivals[selected]}")
    print(f"Mean packet latency: {(sum(arrivals) - sum(injected)) / count:.2f} cycles")
    packet_file = "fft_pair_packets.csv" if transforms == 2 else "fft_packets_compact.csv"
    block_file = "fft_pair_blocks.csv" if transforms == 2 else "fft_blocks.csv"
    (run / "packets.csv").replace(results / packet_file)
    (run / "blocks.csv").replace(results / block_file)
    if animation:
        replay_csv = run / "replay.csv"
        shutil.copyfile(replay_csv, run / "full_packets.csv")
        (run / "full_packets.csv").replace(results / "fft_packets.csv")
        publish_replay(replay_csv, run / "departures.txt", inputs["topology"])
    return cycles, arrivals, injected, frames[0] if transforms == 1 else frames


def run_booksim(run, config):
    result = subprocess.run([SRC / "booksim", config], cwd=run,
                            stdout=subprocess.PIPE, text=True)
    # This BookSim build returns 255 on successful trace runs.
    match = re.search(r"Total cycles until trace completion = (\d+)", result.stdout)
    if not match or result.returncode not in (0, 255):
        raise RuntimeError(result.stdout[-1000:])
    activity = []
    for line in result.stdout.splitlines():
        if line.startswith("GTY_ACTIVITY "):
            _, src, dst, count, interval = line.split()
            cycles = float(interval)
            activity.append([int(src), int(dst), int(count), int(cycles) if cycles.is_integer() else cycles])
    if not activity:
        raise RuntimeError("Missing GTY counters. Rebuild with make -C booksim2/src -j4")
    (run / "link_activity.json").write_text(json.dumps(activity))
    return int(match[1])


def simulate(run, delay, period=0, vcs=None, gty=None):
    trace = prepare(run, vcs, gty)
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


def publish_replay(packets, departures, links=None):
    replay = ROOT / "fft-replay"
    if links is None:
        design = json.loads((ROOT / DESIGN).read_text())
        links = json.loads((ROOT / design["topology"]).read_text())
    with (packets.parent / "fabric.txt").open("w") as file:
        for link in links:
            print(link["ep1"]["outer_id"], link["ep2"]["outer_id"], link["lanes"], file=file)
    (packets.parent / "fabric.txt").replace(replay / "fabric.txt")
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


def phase_starts(run, frame):
    path = run / "memory_stats.json"
    return json.loads(path.read_text())["starts"][frame] if path.exists() else None


def consecutive_report(run, frames, arrivals, injected, delays, period, clock, streaming, active_cores=32):
    """Share a full-duplex PCIe interface across both independent transforms."""
    samples = len(frames[0][0]) * len(frames[0][1])
    stride = len(arrivals) // 2
    transfer = ceil(samples * period)
    returns = []
    for frame in range(2):
        end = (frame + 1) * stride
        received = sorted(arrivals[end - samples:end])
        if not streaming:
            received = [received[-1] + transfer] * samples
        returns.append(received)

    # Serialize samples from both results on the same outgoing PCIe link.
    def transfers(index):
        for ready in returns[index]:
            yield ready, index

    free = 0
    started = [None, None]
    finished = [0, 0]
    for ready, frame in heapq.merge(transfers(0), transfers(1)):
        free = max(free, ready)
        if started[frame] is None:
            started[frame] = ceil(free)
        free += period
        finished[frame] = ceil(free)

    offset = 0 if streaming else transfer
    print(f"PCIe active time per FFT per direction: {transfer} cycles at full utilization")
    with (run / "stages.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["fft", "stage", "start", "end", "elapsed_cycles"])
        for i, outputs in enumerate(frames):
            host_input = (ceil(i * samples * period), ceil((i + 1) * samples * period))
            rows = stage_rows(outputs, arrivals, injected, delays, offset, i * stride,
                              host_input, (started[i], finished[i]), active_cores, phase_starts(run, i))
            print(f"FFT {i + 1}")
            print_stages(rows)
            writer.writerows((i + 1, *row) for row in rows)
    (run / "stages.csv").replace(ROOT / "results/fft_pair_timing.csv")
    elapsed = max(finished)
    gap = abs(finished[1] - finished[0])
    rate = clock * 1_000_000
    with (run / "pair.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["fft", "host_start", "host_finish", "latency_cycles", "latency_us"])
        for i, finish in enumerate(finished):
            start = i * transfer
            latency = finish - start
            writer.writerow([i + 1, start, finish, latency, latency / clock])
            print(f"FFT {i+1}: host cycles {start} -> {finish}, latency {latency} cycles ({latency/clock:.3f} us)")
    (run / "pair.csv").replace(ROOT / "results/fft_pair.csv")
    print(f"Completion interval: {gap} cycles ({gap/clock:.3f} us)")
    if gap:
        print(f"Rate from completion interval: {rate/gap:,.1f} FFT/s")
    print(f"Two-FFT elapsed: {elapsed} cycles, average throughput {2*rate/elapsed:,.1f} FFT/s")
    return elapsed


def stage_rows(outputs, arrivals, injected, delays, offset, base, host_input, host_output, active_cores=32, starts=None):
    total = len(outputs[0]) * len(outputs[1])
    final = output_base(len(outputs[0]), len(outputs[1]), active_cores)
    first, second = outputs
    rows = []

    def span(name, start, end):
        rows.append((name, start, end, end - start))

    def network(name, ids):
        span(name, offset + min(injected[base + i] for i in ids),
             offset + max(arrivals[base + i] for i in ids))

    def compute(name, outputs, phase):
        # Result streaming is counted in the network phase.
        begin = starts[phase] if starts else min(outputs) - delays[phase]
        span(name, offset + begin, offset + max(outputs))

    span("Host to gateway", *host_input)
    network("Input distribution", range(total))
    compute("FFT stage 1", first, 0)
    network("Exchange", range(total, final))
    compute("FFT stage 2", second, 1)
    network("Output collection", range(final, final + total))
    span("Gateway to host", *host_output)
    span("Host to host", host_input[0], host_output[1])
    return rows


def print_stages(rows):
    total = rows[-1][3]  # Host-to-host latency of this FFT, including PCIe.
    width = max(5, len(str(rows[-1][2])))
    print("Phase spans as % of host-to-host latency (phases overlap, so percentages can sum above 100%)")
    for name, start, end, elapsed in rows:
        print(f"{name:22} {start:{width}} -> {end:{width}}   {elapsed:{width}} cycles  {elapsed / total:7.2%}")


def report(run, outputs, arrivals, injected, delays, period, clock, streaming, active_cores=32):
    total = len(outputs[0]) * len(outputs[1])
    final = output_base(len(outputs[0]), len(outputs[1]), active_cores)
    transfer = ceil(total * period)
    offset = 0 if streaming else transfer
    received = [offset + arrivals[i] for i in range(final, final + total)]
    start, finished = return_transfer(received, period, streaming)
    rows = stage_rows(outputs, arrivals, injected, delays, offset, 0, (0, transfer), (start, finished), active_cores,
                      phase_starts(run, 0))
    print(f"PCIe active time per direction: {transfer} cycles at full utilization")
    with (run / "timing.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["stage", "start", "end", "elapsed_cycles"])
        writer.writerows(rows)
    filename = "fft_timing.csv" if streaming else "fft_timing_buffered.csv"
    (run / "timing.csv").replace(ROOT / "results" / filename)
    print_stages(rows)
    print(f"End to end: {finished / clock:.3f} us at {clock} MHz")
    return finished



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--active-cores", type=int, choices=(8, 16, 24, 32),
                        help="Active compute cores (8 for star, 24 for dual12, 16 or 32 otherwise)")
    parser.add_argument("--active-routers", type=int, choices=(2,),
                        help="Use only routers 33 and 34 of the full topology (default all)")
    parser.add_argument("--ffts", type=int, choices=(1, 2), default=1,
                        help="Number of back-to-back independent transforms in compact mode")
    parser.add_argument("--mode", choices=("compact", "legacy"), default="compact",
                        help="Single-pass block scheduling or iterative full trace")
    parser.add_argument("--topology", choices=TOPOLOGIES, default="full",
                        help="Kintex router layout (compact mode)")
    parser.add_argument("--interleaved", action="store_true",
                        help="Stream one sample per core in router round-robin order")
    parser.add_argument("--animation", action="store_true",
                        help="Record router hops for OMNeT++ replay")
    parser.add_argument("--packet", type=int, default=0)
    size_options = parser.add_mutually_exclusive_group()
    size_options.add_argument("--n", type=int, help="FFT size exponent (2^n samples, default 10)")
    size_options.add_argument("--M", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--gty-lane-gbps", "--gty-gbps", type=float, default=float(LANE_GBPS),
                        help="GTY throughput per lane per direction in Gb/s (default 16)")
    parser.add_argument("--gty-latency-cycles", type=int, default=25,
                        help="One-way GTY base delay including both PHYs in network cycles (default 25)")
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
    parser.add_argument("--memory", choices=("ideal", "ddr3"),
                        help="Default ideal. Any memory setting enables DDR3 automatically.")
    mem = parser.add_argument_group("Private memory per compute core")
    mem.add_argument("--rx-buffer-samples", type=int,
                     help="DDR receive slots per core, one 4-byte sample each (256, 0 = unlimited)")
    mem.add_argument("--cache-kib", type=int, help="SRAM capacity in KiB (16)")
    mem.add_argument("--cache-line-bytes", type=int, help="Adjacent bytes per cache line (64)")
    mem.add_argument("--prefetch-lines", type=int, help="Maximum contiguous lines per fetch (4)")
    mem.add_argument("--sram-cycles", type=int, help="SRAM port latency in core cycles (2)")
    mem.add_argument("--sram-bytes-per-cycle", type=int, help="Bytes per core cycle per port (32)")
    mem.add_argument("--dram-latency-ns", type=float, help="First data latency in ns (40)")
    mem.add_argument("--dram-bandwidth", dest="dram_gbytes_per_sec", type=float, help="DDR bandwidth in decimal GB/s per chip (3.2)")
    args = parser.parse_args()
    if not isfinite(args.gty_lane_gbps) or args.gty_lane_gbps <= 0:
        parser.error("--gty-lane-gbps must be finite and positive")
    if not 1 <= args.gty_latency_cycles < 2**31:
        parser.error("--gty-latency-cycles must be a positive 32-bit integer")
    gty = dict(gty_lane_gbps=args.gty_lane_gbps, gty_latency_cycles=args.gty_latency_cycles)
    settings = {k: v for k, v in vars(args).items()
                if k in Memory.__dataclass_fields__ and v is not None}
    if args.memory == "ideal" and settings:
        parser.error("Remove memory settings when selecting ideal memory")
    if args.memory == "ddr3" or settings:
        if args.mode == "legacy":
            parser.error("Use compact mode for private DDR3 memory")
        try:
            mem_config = Memory(**settings)
        except ValueError as error:
            parser.error(str(error))
    else:
        mem_config = None
    if not 0 < args.pcie_efficiency <= 1:
        parser.error("PCIe efficiency must be in (0, 1]")
    n = 10 if args.n is None else args.n
    if args.M is not None:
        if args.M < 32 or args.M & (args.M - 1):
            parser.error("M must be a power of two >= 32")
        n = 2 * (args.M.bit_length() - 1)
    if not 10 <= n <= 28 or args.vcs < 1:
        parser.error("Use an FFT exponent from 10 to 28 and a positive VC count")
    try:
        args.active_cores = resolve_cores(args.topology, args.active_cores, args.active_routers)
    except ValueError as error:
        parser.error(str(error))
    if args.mode == "legacy" and (args.interleaved or args.topology != "full"):
        parser.error("Use compact mode for topology selection and interleaved ingress")
    if args.mode == "legacy" and args.active_cores != 32:
        parser.error("Use compact mode for 16 active cores")
    if args.mode == "legacy" and args.ffts > 1:
        parser.error("Use compact mode for consecutive FFTs")
    if args.mode == "legacy" and n % 2:
        parser.error("Use compact mode for unequal phase block lengths")
    SIZE, second_size = fft_dimensions(n)
    TOTAL = SIZE * second_size
    FINAL = output_base(SIZE, second_size, args.active_cores)
    if not 0 <= args.packet < args.ffts * (FINAL + TOTAL):
        parser.error(f"Packet must be in 0..{args.ffts * (FINAL + TOTAL) - 1}")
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
    else:
        delays = tuple(cost[2] for cost in phase_costs)

    design = json.loads((ROOT / DESIGN).read_text())
    network = json.loads((ROOT / design["booksim_config"]).read_text())
    memory = mem_config.build(clock, core.mhz) if mem_config else None
    print("FFT simulation configuration")
    print(f"Workload    {args.ffts} × {TOTAL:,} points (n={n}) | {args.mode} mode | "
          f"animation {'on' if args.animation else 'off'} | packet {args.packet}")
    print(f"Topology    {args.topology} | {'interleaved' if args.interleaved else 'block-first'} ingress")
    if args.topology == "star":
        print("Active      Gateway 8 | cores 0–7 | 8 direct single-lane links")
    elif args.topology == "dual12":
        print("Active      Gateway 24 | routers 25 and 26 | 12 cores each")
    elif args.active_routers == 2:
        print("Active      Routers 33 and 34 | cores 0–15 | gateway 32")
    print(f"Network     {clock:g} MHz | {args.vcs} VCs/input | "
          f"{network['vc_buf_size']} flits/VC | {network['channel_width']} bits/flit")
    print(f"GTY         {args.gty_lane_gbps:g} Gb/s per lane per direction | "
          f"{args.gty_latency_cycles} base cycles/hop ({1000 * args.gty_latency_cycles / clock:g} ns)")
    print(f"Gateway     {args.gateway} | PCIe Gen3 x{lanes} | {args.pcie_efficiency:.1%} efficiency")
    print(f"Compute     {args.active_cores} cores at {core.mhz:g} MHz | {core.parallel} parallel butterflies/core")
    if mem_config:
        print(f"Memory      Private DDR3 {mem_config.dram_gbytes_per_sec:g} GB/s, {mem_config.dram_latency_ns:g} ns | "
              f"{mem_config.cache_kib} KiB SRAM/core | {mem_config.cache_line_bytes} B/line | "
              f"up to {mem_config.prefetch_lines} lines/fetch")
        capacity = mem_config.rx_buffer_samples
        print("Receive     " + (f"{capacity:,} samples/core ({4 * capacity:,} B)" if capacity else "unlimited"))
        print(f"SRAM        {mem_config.sram_cycles} core cycles | {mem_config.sram_bytes_per_cycle} B/cycle/port")
    else:
        print("Memory      Ideal")
    if args.compute_cycles is not None:
        print(f"Override    {args.compute_cycles} network cycles/block for both phases")
    elif core.butterfly_cycles is not None:
        print(f"Override    {core.cost} core cycles/butterfly")
    else:
        print(f"Butterfly   {core.real_mults} multiplies × {core.mul_cycles} + "
              f"{core.real_adds} adds/subtracts × {core.add_cycles} = {core.cost} core cycles")
    for i, (size, blocks) in enumerate(((SIZE, second_size), (second_size, SIZE))):
        print(f"Phase {i+1}     {blocks} × {size}-point blocks | {phase_costs[i][0]} butterflies/block | "
              f"{delays[i]} network cycles/block" + (" before memory stalls" if memory else ""))
    print(flush=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "results") as folder:
        run = Path(folder)
        streaming = args.gateway == "streaming"
        pacing = period if streaming else 0
        if args.mode == "legacy":
            cycles, trace, arrivals = simulate(run, delays[0], pacing, args.vcs, gty=gty)
            injected = export(run, trace, arrivals, args.packet, args.animation)
            outputs = stage_outputs(trace, arrivals, delays[0])
            counters = [[0, 0, 0] for _ in range(32)]
            for phase, blocks in enumerate(outputs):
                for block in range(len(blocks)):
                    counters[block % 32][phase] += 1
                    counters[block % 32][2] += delays[phase]
            (run / "core_activity.json").write_text(json.dumps(counters))
            last = max(arrivals.values())
        else:
            setup(run)
            cycles, arrivals, injected, outputs = compact_run(
                run, delays[0], period, args.vcs, args.packet, animation=args.animation,
                n=n, second_delay=delays[1], transforms=args.ffts, buffered=not streaming,
                topology=args.topology, interleaved=args.interleaved, active_cores=args.active_cores,
                active_routers=args.active_routers, memory=memory, gty=gty)
            last = max(arrivals)
        print(f"BookSim completion: {cycles} cycles | last arrival: {last}")
        if args.ffts == 2:
            elapsed = consecutive_report(run, outputs, arrivals, injected, delays, period, clock, streaming, args.active_cores)
        else:
            elapsed = report(run, outputs, arrivals, injected, delays, period, clock, streaming, args.active_cores)
        report_utilization(run, ROOT / "results", core, clock, period, elapsed, args.ffts,
                           phase_costs, override=args.compute_cycles is not None,
                           topology=args.topology, interleaved=args.interleaved, gty=gty)
        if memory:
            report_memory(run, ROOT / "results", elapsed, args.ffts)
