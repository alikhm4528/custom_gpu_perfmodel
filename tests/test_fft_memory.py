import csv
import json

import pytest

import run_fft as fft
from fft_memory import Memory


def test_memory_config_has_no_access_plan():
    config = Memory(sram_bytes_per_cycle=4).build(500, 1000)
    assert config["latency_cycles"] == 20
    assert config["cycles_per_byte"] * 64 == 10
    assert config["core_mhz"] == 1000
    assert "plans" not in config and "stats" not in config


@pytest.mark.parametrize("settings", [
    dict(cache_kib=0), dict(cache_line_bytes=48), dict(cache_kib=1, cache_line_bytes=1024),
    dict(prefetch_lines=0), dict(sram_cycles=0), dict(sram_bytes_per_cycle=0),
    dict(dram_gbytes_per_sec=0), dict(dram_latency_ns=-1), dict(dram_gbytes_per_sec=float("nan")),
])
def test_invalid_memory(settings):
    with pytest.raises(ValueError):
        Memory(**settings)


def simulate(tmp_path, settings, n=11, transforms=2, topology="star"):
    tmp_path.mkdir()
    fft.setup(tmp_path)
    sizes = fft.fft_dimensions(n)
    costs = [fft.Core().block(m, 500) for m in sizes]
    delays = [cost[2] for cost in costs]
    config = settings.build(500, 500)
    _, arrivals, issued, outputs = fft.compact_run(
        tmp_path, delays[0], fft.pcie_parameters(0.85)[2], 8, 0,
        results=tmp_path / "results", n=n, second_delay=delays[1],
        transforms=transforms, topology=topology, interleaved=True, memory=config)
    return arrivals, issued, outputs


booksim = pytest.mark.skipif(not (fft.ROOT / fft.SRC / "booksim").exists(), reason="Build BookSim first")


@booksim
def test_runtime_cache_prefetch_and_cold_blocks(tmp_path):
    for fetch in (1, 4):
        path = tmp_path / str(fetch)
        simulate(path, Memory(prefetch_lines=fetch), n=11, transforms=1)
        stats = json.loads((path / "receivers.json").read_text())
        for row in stats:
            # Four 64-point and eight 32-point blocks per core.
            misses = 32 if fetch == 1 else 12
            assert row["line_misses"] == row["read_requests"] == misses
            assert row["line_hits"] == 4 * 4 * 6 + 8 * 2 * 5 - misses
            assert row["dram_read_bytes"] == row["dram_write_bytes"] == 2048
            assert row["writebacks"] == 0


@booksim
def test_runtime_dirty_evictions(tmp_path):
    path = tmp_path / "small"
    simulate(path, Memory(cache_kib=1, rx_buffer_samples=0), n=17, transforms=1)
    for row in json.loads((path / "receivers.json").read_text()):
        assert row["writebacks"] > 0
        assert row["dram_read_bytes"] > 2 * 4 * 131072 // 8
        assert row["dram_write_bytes"] == 2 * 4 * 131072 // 8 + 64 * row["writebacks"]
        assert row["line_misses"] == row["read_requests"]


@booksim
def test_runtime_sram_clock_conversion(tmp_path):
    fft.setup(tmp_path)
    config = Memory(sram_bytes_per_cycle=4).build(500, 1000)
    fft.compact_run(tmp_path, 70, fft.pcie_parameters(0.85)[2], 8, 0,
                    results=tmp_path / "results", n=10, memory=config)
    for row in json.loads((tmp_path / "receivers.json").read_text()):
        assert row["sram_stall_cycles"] == 2 * 5 * (2 + 16 - 14)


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


@booksim
def test_dual12_partial_groups(tmp_path):
    path = tmp_path / "dual12"
    arrivals, issued, _ = simulate(path, Memory(rx_buffer_samples=4), topology="dual12")
    order = [i for pair in zip(range(12), range(12, 24)) for i in pair]
    expected = order * 64 + list(range(8)) * 64
    stride = len(arrivals) // 2
    for base in (0, stride):
        ids = sorted(range(base, base + 2048), key=issued.__getitem__)
        assert [((pid - base) // 64) % 24 for pid in ids] == expected
    rows = json.loads((path / "memory_stats.json").read_text())["cores"]
    assert len(rows) == 24
    for i, row in enumerate(rows):
        assert row["rx_peak_samples"] <= 4
        assert row["rx_admitted_samples"] == 2 * ((1 + (i < 8)) * 64 + (2 + (i < 16)) * 32)
