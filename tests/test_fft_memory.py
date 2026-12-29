import csv
import json

import pytest

import run_fft as fft
from fft_memory import Memory


def test_working_set_and_prefetch():
    steps, hot = Memory(cache_kib=4).program(1024, 8960, 500, 500)
    assert (steps, hot) == Memory(cache_kib=16).program(1024, 8960, 500, 500)
    assert hot["read_requests"] == 16
    assert hot["dram_read_bytes"] == hot["dram_write_bytes"] == 4096
    assert hot["writebacks"] == 0
    assert hot["line_hits"] + hot["line_misses"] == 64 * 10
    assert sum(t for t in steps if t > 0) == 8960 + 40
    _, single = Memory(prefetch_lines=1).program(1024, 8960, 500, 500)
    assert single["read_requests"] == 64
    assert single["dram_read_bytes"] == 4096
    _, small = Memory(cache_kib=2).program(1024, 8960, 500, 500)
    assert small["writebacks"] > 0
    assert small["dram_read_bytes"] > hot["dram_read_bytes"]
    assert small["dram_write_bytes"] == 4096 + 64 * small["writebacks"]


def test_sram_and_ddr_clock_domains():
    config = Memory(sram_bytes_per_cycle=4).build((32, 32), (70, 70), 500, 1000)
    assert config["latency_cycles"] == 20
    assert config["cycles_per_byte"] * 64 == 10
    assert config["stats"][0]["sram_stall_cycles"] == 5 * (2 + 16 - 14)


@pytest.mark.parametrize("settings", [
    dict(cache_kib=0), dict(cache_line_bytes=48), dict(cache_kib=1, cache_line_bytes=1024),
    dict(prefetch_lines=0), dict(sram_cycles=0), dict(sram_bytes_per_cycle=0),
    dict(dram_gbytes_per_sec=0), dict(dram_latency_ns=-1), dict(dram_gbytes_per_sec=float("nan")),
])
def test_invalid_memory(settings):
    with pytest.raises(ValueError):
        Memory(**settings)


def simulate(tmp_path, settings, n=11, transforms=2):
    tmp_path.mkdir()
    fft.setup(tmp_path)
    sizes = fft.fft_dimensions(n)
    costs = [fft.Core().block(m, 500) for m in sizes]
    delays = [cost[2] for cost in costs]
    program = settings.build(sizes, delays, 500, 500)
    _, arrivals, issued, outputs = fft.compact_run(
        tmp_path, delays[0], fft.pcie_parameters(0.85)[2], 8, 0,
        results=tmp_path / "results", n=n, second_delay=delays[1],
        transforms=transforms, topology="star", interleaved=True, memory=program)
    return arrivals, issued, outputs


booksim = pytest.mark.skipif(not (fft.ROOT / fft.SRC / "booksim").exists(), reason="Build BookSim first")


@booksim
def test_memory_barriers_and_accounting(tmp_path):
    path = tmp_path / "pair"
    arrivals, injected, frames = simulate(path, Memory())
    with (path / "results/fft_pair_blocks.csv").open() as stream:
        blocks = [list(map(int, row)) for row in list(csv.reader(stream))[1:]]
    totals = [0] * 8
    free = [0] * 8
    stride = len(arrivals) // 2
    for frame, (first, second) in enumerate(frames):
        base = frame * stride
        exchange = base + 2048
        ready = [0] * 64
        for u, finish in enumerate(first):
            for q in range(64):
                if u % 8 == q % 8:
                    arrived = finish + q
                else:
                    assert injected[exchange] >= finish + q
                    arrived = arrivals[exchange]
                    exchange += 1
                ready[q] = max(ready[q], arrived)
        for i, phase, block, core, start, finish in blocks:
            if i != frame + 1:
                continue
            pos = base + block * 64
            last = max(arrivals[pos:pos+64]) if phase == 1 else ready[block]
            # Last group of four inputs must commit before the first read.
            assert start >= max(last + 23, free[core])
            free[core] = finish
            totals[core] += finish - start
            if phase == 2:
                assert injected[exchange + block * 32] >= finish
    stats = json.loads((path / "memory_stats.json").read_text())
    for row in stats["cores"]:
        assert row["dram_write_bytes"] == row["dram_read_bytes"] == 4096
        assert totals[row["core"]] == 2 * (4 * 336 + 8 * 140) + row["dram_stall_cycles"] + row["sram_stall_cycles"]


@booksim
def test_bandwidth_and_latency_change_completion(tmp_path):
    def ticks(name, **kwargs):
        arrivals, _, _ = simulate(tmp_path / name, Memory(**kwargs), n=10, transforms=1)
        return max(arrivals)
    baseline = ticks("default")
    assert ticks("slow", dram_gbytes_per_sec=0.4) > baseline
    assert ticks("latency", dram_latency_ns=200) > baseline
    assert ticks("narrow", sram_bytes_per_cycle=1) > baseline


@pytest.mark.parametrize("capacity", [-1, 2**31])
def test_invalid_rx_capacity(capacity):
    with pytest.raises(ValueError):
        Memory(rx_buffer_samples=capacity)


@booksim
def test_unlimited_and_sufficient_space_match(tmp_path):
    previous = simulate(tmp_path / "unlimited", Memory(rx_buffer_samples=0))
    roomy = simulate(tmp_path / "roomy", Memory(rx_buffer_samples=4096))
    assert previous == roomy
    stats = json.loads((tmp_path / "roomy/memory_stats.json").read_text())
    for row in stats["cores"]:
        assert 0 < row["rx_peak_samples"] < 4096
        assert row["rx_blocked_cycles"] == row["rx_extra_writes"] == 0


@booksim
def test_backpressure_reaches_gateway(tmp_path):
    unlimited, earlier, _ = simulate(tmp_path / "baseline", Memory(rx_buffer_samples=0),
                                     n=12, transforms=1)
    arrivals, injected, _ = simulate(tmp_path / "tight", Memory(rx_buffer_samples=1),
                                     n=12, transforms=1)
    # One slot cannot combine four samples. Masked writes must still drain,
    # and the gateway's injection time must reflect upstream credit stalls.
    assert max(injected[:4096]) > max(earlier[:4096])
    assert max(arrivals) > max(unlimited)
    assert len(arrivals) == len(unlimited)
    stats = json.loads((tmp_path / "tight/memory_stats.json").read_text())
    for row in stats["cores"]:
        assert row["rx_peak_samples"] == 1
        assert row["rx_blocked_cycles"] > 0
        assert row["rx_admitted_samples"] == 2 * 4096 // 8
        assert row["rx_partial_writes"] == row["rx_admitted_samples"]
        assert row["dram_write_bytes"] == 16 * row["rx_partial_writes"]


@booksim
def test_partial_groups_across_frames(tmp_path):
    simulate(tmp_path / "two", Memory(rx_buffer_samples=5))
    stats = json.loads((tmp_path / "two/memory_stats.json").read_text())
    for row in stats["cores"]:
        assert row["rx_peak_samples"] == 5
        assert row["rx_admitted_samples"] == 1024
        assert row["rx_extra_writes"] > 0
        assert row["dram_write_bytes"] == 4096 + 16 * row["rx_extra_writes"]
