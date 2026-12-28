"""Check the optimized scheduler against the full dependency trace."""
import pytest

import run_fft as fft


@pytest.mark.skipif(not (fft.ROOT / fft.SRC / "booksim").exists(),
                    reason="Build BookSim before running the replay comparison")
def test_single_pass_matches_1024_point_replay(tmp_path):
    period = fft.pcie_parameters(0.85)[2]
    delay = fft.Core().block(32, 500)[2]
    legacy = tmp_path / "legacy"
    compact = tmp_path / "compact"
    for run in (legacy, compact):
        run.mkdir()
    old_cycles, trace, old_arrivals = fft.simulate(legacy, delay, period, 8)
    expected_injections = {}
    with (legacy / "events").open() as events:
        starts = {}
        for line in events:
            if "Injecting flit " in line:
                fields = line.split()
                starts[int(fields[6])] = int(fields[0])
            elif "Ejecting flit " in line:
                fields = line.split()
                expected_injections[int(fields[8].rstrip(")"))] = starts[int(fields[6])]
    fft.setup(compact)
    cycles, arrivals, injected, outputs = fft.compact_run(compact, delay, period, 8, 0,
                                                         results=compact / "results")
    assert not (compact / "events").exists()
    assert cycles == old_cycles
    assert len(arrivals) == len(old_arrivals) == 3040
    assert all(t == old_arrivals[i] for i, t in enumerate(arrivals))
    assert all(t == expected_injections[i] for i, t in enumerate(injected))
    assert tuple(outputs) == fft.stage_outputs(trace, old_arrivals, delay)
    assert fft.return_transfer(arrivals[fft.FINAL:], period, True)[1] == 2855


def test_odd_exponent_dimensions():
    assert fft.fft_dimensions(18) == (512, 512)
    assert fft.fft_dimensions(19) == (1024, 512)


@pytest.mark.skipif(not (fft.ROOT / fft.SRC / "booksim").exists(),
                    reason="Build BookSim before running the rectangular FFT")
def test_rectangular_2048_point_schedule(tmp_path):
    fft.setup(tmp_path)
    first_size, second_size = fft.fft_dimensions(11)
    delay1 = fft.Core().block(first_size, 500)[2]
    delay2 = fft.Core().block(second_size, 500)[2]
    period = fft.pcie_parameters(0.85)[2]
    _, arrivals, injected, (first, second) = fft.compact_run(
        tmp_path, delay1, period, 8, 0, results=tmp_path / "results", n=11, second_delay=delay2
    )
    samples = first_size * second_size
    assert len(arrivals) == 3 * samples - samples // 32
    assert len(first) == second_size
    assert len(second) == first_size
    incoming = [0] * first_size
    packet = samples
    for block, finish in enumerate(first):
        lo = block * first_size
        assert finish == max(arrivals[lo:lo + first_size]) + delay1
        for target in range(first_size):
            if block % 32 == target % 32:
                received = finish + target
            else:
                assert injected[packet] >= finish + target
                received = arrivals[packet]
                packet += 1
            incoming[target] = max(incoming[target], received)
    core_free = first[:]
    for target, finish in enumerate(second):
        core = target % 32
        assert finish == max(incoming[target], core_free[core]) + delay2
        core_free[core] = finish
        for offset in range(second_size):
            assert injected[packet] >= finish + offset
            packet += 1
    assert packet == len(arrivals)


@pytest.mark.skipif(not (fft.ROOT / fft.SRC / "booksim").exists(), reason="Build BookSim first")
@pytest.mark.parametrize("n", [10, 11])
def test_consecutive_ffts_share_cores(tmp_path, n):
    fft.setup(tmp_path)
    period = fft.pcie_parameters(0.85)[2]
    width, height = fft.fft_dimensions(n)
    delays = [fft.Core().block(size, 500)[2] for size in (width, height)]
    _, arrivals, injected, frames = fft.compact_run(
        tmp_path, delays[0], period, 8, 0, results=tmp_path / "results",
        n=n, second_delay=delays[1], transforms=2)
    samples = width * height
    stride = 3 * samples - samples // 32
    assert len(arrivals) == stride * 2
    assert injected[stride] < max(arrivals[stride-samples:stride])
    free = [0] * 32
    for index, (first, second) in enumerate(frames):
        base = index * stride
        ready = [0] * width
        pid = base + samples
        for block, finish in enumerate(first):
            owner = block % 32
            start = base + block * width
            assert finish == max(free[owner], max(arrivals[start:start+width])) + delays[0]
            free[owner] = finish
            for target in range(width):
                available = finish + target
                if target % 32 != owner:
                    assert injected[pid] >= available
                    available = arrivals[pid]
                    pid += 1
                ready[target] = max(ready[target], available)
        for block, finish in enumerate(second):
            owner = block % 32
            assert finish == max(free[owner], ready[block]) + delays[1]
            free[owner] = finish
            for offset in range(height):
                assert injected[pid] >= finish + offset
                pid += 1
        assert pid == base + stride


@pytest.mark.parametrize("mode,routers,edges,lanes", [
    ("full", 4, 42, 16), ("striped", 4, 42, 16), ("ring", 4, 40, 14),
    ("mixed", 4, 40, 16), ("cube", 8, 52, 15),
])
def test_router_lanes(tmp_path, monkeypatch, mode, routers, edges, lanes):
    import json
    fft.setup(tmp_path)
    monkeypatch.chdir(tmp_path)
    design = json.loads(fft.DESIGN.read_text())
    order = fft.configure_fabric(design, mode)
    assert sorted(order) == list(range(32))
    links = json.loads(fft.Path(design["topology"]).read_text())
    assert len(links) == edges
    used = [set() for _ in range(33 + routers)]
    used[32].update(range(8))
    owners = {}
    for link in links:
        assert link["gbps_per_direction"] == 16 * link["lanes"]
        for ep in (link["ep1"], link["ep2"]):
            pins = used[ep["outer_id"]]
            assert not pins.intersection(ep["gty_lanes"])
            pins.update(ep["gty_lanes"])
        if link["ep1"]["outer_id"] < 32:
            owners[link["ep1"]["outer_id"]] = link["ep2"]["outer_id"]
    assert used[32] == set(range(16))
    assert all(pins == set(range(lanes)) for pins in used[33:])
    assert [owners[i] for i in order] == list(range(33, 33 + routers)) * (32 // routers)


@pytest.mark.skipif(not (fft.ROOT / fft.SRC / "booksim").exists(), reason="Build BookSim first")
@pytest.mark.parametrize("mode", fft.TOPOLOGIES)
def test_interleaved_two_transforms(tmp_path, mode):
    fft.setup(tmp_path)
    width, height = fft.fft_dimensions(13)
    _, arrivals, injected, frames = fft.compact_run(
        tmp_path, 30, fft.pcie_parameters(0.85)[2], 8, 0, results=tmp_path / "results",
        n=13, transforms=2, topology=mode, interleaved=True, buffered=mode == "mixed")
    stride = len(arrivals) // 2
    group = {"striped": 1, "cube": 4}.get(mode, 8)
    order = [r * group + k for k in range(group) for r in range(32 // group)]
    for frame, (first, _) in enumerate(frames):
        base = frame * stride
        expected = [base + (batch + core) * width + q
                    for batch in range(0, height, 32) for q in range(width) for core in order]
        assert sorted(range(base, base + width * height), key=injected.__getitem__) == expected
        for block, finish in enumerate(first):
            start = base + block * width
            assert finish >= max(arrivals[start:start + width]) + 30
