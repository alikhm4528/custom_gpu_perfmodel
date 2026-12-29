"""Core-managed FFT working set and private DDR3 controller parameters."""
import csv
import json
from collections import OrderedDict
from dataclasses import asdict, dataclass
from math import ceil, isfinite


@dataclass(frozen=True)
class Memory:
    rx_buffer_samples: int = 256
    cache_kib: int = 16
    cache_line_bytes: int = 64
    prefetch_lines: int = 4
    sram_cycles: int = 2
    sram_bytes_per_cycle: int = 32
    dram_latency_ns: float = 40
    dram_gbytes_per_sec: float = 3.2  # decimal GB/s, one x16 chip at 1600 MT/s

    def __post_init__(self):
        if not 0 <= self.rx_buffer_samples <= 2**31 - 1:
            raise ValueError("Receive buffer size must be in 0..2147483647 samples (0 = unlimited)")
        line = self.cache_line_bytes
        if line < 16 or line & (line - 1) or line * 2 > self.cache_kib * 1024:
            raise ValueError("Use power-of-two lines of at least 16 B and space for two lines")
        if self.prefetch_lines < 1 or self.sram_cycles < 1 or self.sram_bytes_per_cycle < 1:
            raise ValueError("Prefetch count, SRAM latency and port width must be positive")
        if not isfinite(self.dram_latency_ns) or self.dram_latency_ns < 0:
            raise ValueError("DDR first-data latency must be finite and nonnegative")
        if not isfinite(self.dram_gbytes_per_sec) or self.dram_gbytes_per_sec <= 0:
            raise ValueError("DDR bandwidth must be finite and positive")

    def program(self, size, arithmetic, clock, core_mhz):
        """Plan a block once. Each core replays it against its own live DDR queue."""
        levels = size.bit_length() - 1
        line = min(self.cache_line_bytes, size * 4)
        capacity = self.cache_kib * 1024 // line
        lines = size * 4 // line
        cache = OrderedDict()
        steps = []
        hits = misses = reads = writebacks = fetched = 0
        # One pipelined read and one write port. Latency for first read and
        # final write, with the remaining SRAM traffic overlapping arithmetic.
        beats = ceil(size * 4 / self.sram_bytes_per_cycle)
        port_cycles = ceil((beats - 1) * clock / core_mhz)
        latency = ceil(2 * self.sram_cycles * clock / core_mhz)
        sram_stall = 0
        for stage in range(levels):
            # Radix-2 partners are separated by 2**stage complex samples.
            stride = (4 << stage) // line
            if stride:
                order = (base + i + side for base in range(0, lines, 2 * stride)
                         for i in range(stride) for side in (0, stride))
            else:
                order = iter(range(lines))
            for index in order:
                if index in cache:
                    hits += 1
                else:
                    misses += 1
                    # Leave room for the other operand. Coalesce only adjacent
                    # missing lines within this block, never crossing its end.
                    limit = min(lines, index + min(self.prefetch_lines, capacity // 2))
                    end = index + 1
                    while end < limit and end not in cache:
                        end += 1
                    count = end - index
                    while len(cache) + count > capacity:
                        _, dirty = cache.popitem(last=False)
                        if dirty:
                            steps.append(-line)
                            writebacks += 1
                    steps.append(-count * line)
                    fetched += count
                    reads += 1
                    for key in range(index, end):
                        cache[key] = False
                cache.move_to_end(index)
                # Final results stream to the existing output queue. The
                # consumed input is dead and never needs another writeback.
                cache[index] = stage + 1 < levels
            work = arithmetic * (stage + 1) // levels - arithmetic * stage // levels
            stall = latency + max(0, port_cycles - work)
            sram_stall += stall
            steps.append(work + stall)
        stats = dict(line_hits=hits, line_misses=misses, read_requests=reads,
                     writebacks=writebacks, dram_read_bytes=fetched * line,
                     dram_write_bytes=size * 4 + writebacks * line,
                     sram_stall_cycles=sram_stall)
        return steps, stats

    def build(self, sizes, delays, clock, core_mhz):
        programs, stats = zip(*(self.program(m, d, clock, core_mhz)
                                for m, d in zip(sizes, delays)))
        return dict(latency_cycles=self.dram_latency_ns * clock / 1000,
                    cycles_per_byte=clock / (1000 * self.dram_gbytes_per_sec),
                    plans=programs, stats=stats, settings=asdict(self))


def report_memory(run, results, elapsed, transforms):
    record = json.loads((run / "memory_stats.json").read_text())
    prefix = "fft_pair" if transforms == 2 else "fft"
    rows = record["cores"]
    for row in rows:
        requests = row["line_hits"] + row["line_misses"]
        row["line_hit_pct"] = 100 * row["line_hits"] / requests
        traffic = row["dram_read_bytes"] + row["dram_write_bytes"]
        row["dram_bus_pct"] = 100 * traffic * record["cycles_per_byte"] / elapsed
    with (results / f"{prefix}_memory.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    summary = results / f"{prefix}_performance.json"
    data = json.loads(summary.read_text())
    data["memory"] = record
    summary.write_text(json.dumps(data, indent=2) + "\n")
    def average(key):
        return sum(r[key] for r in rows) / len(rows)
    print("Private memory per active core (average)")
    print(f"  SRAM line hits {average('line_hit_pct'):.2f}% | DDR bus {average('dram_bus_pct'):.2f}%")
    print(f"  DDR read {average('dram_read_bytes'):,.0f} B | write {average('dram_write_bytes'):,.0f} B")
    print(f"  In-block stalls: SRAM {average('sram_stall_cycles'):,.0f} | "
          f"DDR {average('dram_stall_cycles'):,.0f} network cycles")
    print(f"  RX peak {max(r['rx_peak_samples'] for r in rows):,} samples (busiest core) | "
          f"router blocked {average('rx_blocked_cycles'):,.1f} cycles/core | "
          f"extra DDR writes {average('rx_extra_writes'):,.1f}/core")
    print(f"  Details in results/{prefix}_memory.csv")
