"""Host-to-host utilization for one complete FFT simulation."""
import csv
import json
from collections import defaultdict
from statistics import mean


def compute_rates(core, active_count, phases, clock, elapsed):
    """Each phase supplies (completed blocks, butterflies per block)."""
    operations = core.real_mults + core.real_adds
    work = sum(count * butterflies for count, butterflies in phases) * operations
    peak = active_count * core.parallel * core.mhz * operations / core.cost / 1000
    achieved = work * clock / elapsed / 1000
    return dict(operations=work, ideal_gflops_equivalent=peak,
                achieved_gflops_equivalent=achieved,
                peak_percent=100 * achieved / peak if peak else None)


def link_rows(activity, elapsed, gateway, samples, period):
    rows = []
    for (src, dst), (flits, interval) in sorted(activity.items()):
        busy = flits * interval
        if not 0 <= busy <= elapsed or (dst, src) not in activity:
            raise ValueError(f"Invalid GTY counters for {src} -> {dst}")
        rows.append(dict(link="GTY", source=src, destination=dst, flits=flits,
                         busy_cycles=busy, utilization_pct=100 * busy / elapsed))
    # PCIe payload transfers can occupy a fraction of a network clock.
    busy = float(samples * period)
    for src, dst in (("host", gateway), (gateway, "host")):
        rows.append(dict(link="PCIe", source=src, destination=dst, flits=None,
                         busy_cycles=busy, utilization_pct=100 * busy / elapsed))
    return rows


def write_rows(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def report_utilization(run, results, core, clock, period, elapsed, transforms,
                       block_costs, override=False, topology="full", interleaved=False, gty=None):
    counters = json.loads((run / "core_activity.json").read_text())
    gateway = len(counters)
    active = [i for i, row in enumerate(counters) if row[0] or row[1]]
    cores = []
    for i, (first, second, busy) in enumerate(counters):
        if not 0 <= busy <= elapsed:
            raise ValueError(f"Invalid busy time for core {i}")
        cores.append(dict(core=i, phase1_blocks=first, phase2_blocks=second,
                          busy_cycles=busy, utilization_pct=100 * busy / elapsed))
    counts = [sum(row[k] for row in counters) for k in (0, 1)]
    phases = [(count, cost[0]) for count, cost in zip(counts, block_costs)]
    rates = compute_rates(core, len(active), phases, clock, elapsed)
    # Each phase has as many blocks as the other phase has samples per block.
    samples = counts[0] * counts[1] // transforms
    activity = {(src, dst): (flits, interval) for src, dst, flits, interval in
                json.loads((run / "link_activity.json").read_text())}
    links = link_rows(activity, elapsed, gateway, samples, period)
    prefix = "fft_pair" if transforms == 2 else "fft"
    write_rows(results / f"{prefix}_cores.csv", cores)
    write_rows(results / f"{prefix}_links.csv", links)
    avg = mean(cores[i]["utilization_pct"] for i in active)
    summary = dict(topology=topology, interleaved=interleaved, points=samples // transforms,
                   network_mhz=clock, core_mhz=core.mhz, parallel=core.parallel,
                   host_cycles=elapsed, transforms=transforms, active_cores=len(active),
                   mean_active_core_pct=avg, compute_override=override, **rates)
    if gty:
        summary.update(gty)
    (results / f"{prefix}_performance.json").write_text(json.dumps(summary, indent=2) + "\n")

    print(f"\nUtilization over {elapsed:,} host-to-host cycles")
    print(f"Active cores   {avg:.2f}% average ({len(active)} of {gateway} enabled)")
    groups = defaultdict(list)
    for row in cores:
        groups[row["busy_cycles"]].append(row["core"])
    for busy, ids in groups.items():
        print(f"  Cores {','.join(map(str, ids))}   {100 * busy / elapsed:.2f}% each")
    print(f"PCIe payload   {links[-1]['utilization_pct']:.2f}% in each direction")
    print("GTY links      A -> B    B -> A")
    for (a, b), (flits, interval) in sorted(activity.items()):
        if a < b:
            reverse, spacing = activity[b, a]
            print(f"  {a:2} <-> {b:2}   {100 * flits * interval / elapsed:7.2f}%  "
                  f"{100 * reverse * spacing / elapsed:7.2f}%")
    print("Fixed-point compute (GFLOP/s equivalent)")
    print(f"  Ideal {rates['ideal_gflops_equivalent']:.3f} | "
          f"Achieved {rates['achieved_gflops_equivalent']:.3f}", end="")
    pct = rates["peak_percent"]
    print(f" | {pct:.2f}% of ideal" if pct is not None else "")
    if override:
        print("  Timing override enabled. Ideal uses the configured butterfly cost.")
    print(f"Reports in results/{prefix}_{{cores.csv,links.csv,performance.json}}")
    return summary
