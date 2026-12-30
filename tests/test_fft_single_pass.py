"""Check the optimized scheduler against the full dependency trace."""
import pytest

import run_fft as fft
from generate_kintex_topology import MULTI_ROUTER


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
@pytest.mark.parametrize("cores", [8, 16, 24, 32])
def test_consecutive_ffts_share_cores(tmp_path, n, cores):
    fft.setup(tmp_path)
    period = fft.pcie_parameters(0.85)[2]
    width, height = fft.fft_dimensions(n)
    delays = [fft.Core().block(size, 500)[2] for size in (width, height)]
    _, arrivals, injected, frames = fft.compact_run(
        tmp_path, delays[0], period, 8, 0, results=tmp_path / "results",
        n=n, second_delay=delays[1], transforms=2, active_cores=cores,
        topology={8: "star", 24: "dual12"}.get(cores, "full"))
    samples = width * height
    stride = 2 * samples + sum(i % cores != j % cores
                               for i in range(height) for j in range(width))
    assert len(arrivals) == stride * 2
    assert injected[stride] < max(arrivals[stride-samples:stride])
    free = [0] * cores
    for index, (first, second) in enumerate(frames):
        base = index * stride
        ready = [0] * width
        pid = base + samples
        for block, finish in enumerate(first):
            owner = block % cores
            start = base + block * width
            assert finish == max(free[owner], max(arrivals[start:start+width])) + delays[0]
            free[owner] = finish
            for target in range(width):
                available = finish + target
                if target % cores != owner:
                    assert injected[pid] >= available
                    available = arrivals[pid]
                    pid += 1
                ready[target] = max(ready[target], available)
        for block, finish in enumerate(second):
            owner = block % cores
            assert finish == max(free[owner], ready[block]) + delays[1]
            free[owner] = finish
            for offset in range(height):
                assert injected[pid] >= finish + offset
                pid += 1
        assert pid == base + stride


@pytest.mark.parametrize("mode,routers,edges,lanes", [
    ("full", 4, 42, 16), ("striped", 4, 42, 16), ("ring", 4, 40, 14),
    ("mixed", 4, 40, 16), ("cube", 8, 52, 15), ("dual12", 2, 27, 16),
])
def test_router_lanes(tmp_path, monkeypatch, mode, routers, edges, lanes):
    import json
    fft.setup(tmp_path)
    monkeypatch.chdir(tmp_path)
    design = json.loads(fft.DESIGN.read_text())
    order = fft.configure_fabric(design, mode)
    gateway = 24 if mode == "dual12" else 32
    assert sorted(order) == list(range(gateway))
    links = json.loads(fft.Path(design["topology"]).read_text())
    assert len(links) == edges
    used = [set() for _ in range(gateway + 1 + routers)]
    used[gateway].update(range(8))
    owners = {}
    for link in links:
        assert link["gbps_per_direction"] == 16 * link["lanes"]
        for ep in (link["ep1"], link["ep2"]):
            pins = used[ep["outer_id"]]
            assert not pins.intersection(ep["gty_lanes"])
            pins.update(ep["gty_lanes"])
        if link["ep1"]["outer_id"] < gateway:
            owners[link["ep1"]["outer_id"]] = link["ep2"]["outer_id"]
    assert used[gateway] == set(range(12 if mode == "dual12" else 16))
    assert all(pins == set(range(lanes)) for pins in used[gateway + 1:])
    assert [owners[i] for i in order] == list(range(gateway + 1, gateway + 1 + routers)) * (gateway // routers)


@pytest.mark.skipif(not (fft.ROOT / fft.SRC / "booksim").exists(), reason="Build BookSim first")
@pytest.mark.parametrize("mode", MULTI_ROUTER)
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

@pytest.mark.skipif(not (fft.ROOT / fft.SRC / "booksim").exists(), reason="Build BookSim first")
@pytest.mark.parametrize("mode", MULTI_ROUTER)
def test_half_board_replay(tmp_path, monkeypatch, mode):
    import csv
    fft.setup(tmp_path)
    monkeypatch.setattr(fft, "ROOT", tmp_path)
    (tmp_path / "fft-replay").mkdir()
    _, arrivals, injected, _ = fft.compact_run(
        tmp_path, 140, fft.pcie_parameters(0.85)[2], 8, 0, results=tmp_path / "results",
        active_cores=16, topology=mode, interleaved=True, animation=True)
    group = {"striped": 1, "cube": 4}.get(mode, 8)
    order = [r * group + k for k in range(group) for r in range(32 // group)][:16]
    active = sorted(order)
    expected = [(32, active[b % 16]) for b in range(32) for _ in range(32)]
    expected += [(src, dst) for src in active * 2 for dst in active * 2 if src != dst]
    expected += [(active[b % 16], 32) for b in range(32) for _ in range(32)]
    assert len(arrivals) == len(expected) == 3008
    assert [expected[i][1] for i in sorted(range(1024), key=injected.__getitem__)] == order * 64
    with (tmp_path / "fft-replay/fft_packets.csv").open() as stream:
        packets = sorted(csv.DictReader(stream), key=lambda row: int(row["packet"]))
    assert [(int(row["source"]), int(row["destination"])) for row in packets] == expected


@pytest.mark.skipif(not (fft.ROOT / fft.SRC / "booksim").exists(), reason="Build BookSim first")
@pytest.mark.parametrize("interleaved", [False, True])
def test_two_routers_only(tmp_path, monkeypatch, interleaved):
    import csv
    fft.setup(tmp_path)
    monkeypatch.setattr(fft, "ROOT", tmp_path)
    (tmp_path / "fft-replay").mkdir()
    _, arrivals, injected, _ = fft.compact_run(
        tmp_path, 140, fft.pcie_parameters(0.85)[2], 8, 0, results=tmp_path / "results",
        active_cores=16, active_routers=2, interleaved=interleaved, animation=True, transforms=2)
    assert len(arrivals) == 6016
    with (tmp_path / "fft-replay/fft_packets.csv").open() as stream:
        packets = list(csv.DictReader(stream))
    hops = {int(hop.split("@")[0]) for p in packets for hop in p["router@cycle"].split(" -> ")}
    assert hops == set(range(16)) | {32, 33, 34}
    incoming = sorted((p for p in packets if p["phase"] == "input"),
                      key=lambda p: injected[int(p["packet"])])
    if interleaved:
        expected = [i + offset for i in range(8) for offset in (0, 8)] * 128
    else:
        expected = [i for i in range(16) for _ in range(32)] * 4
    assert [int(p["destination"]) for p in incoming] == expected


def test_star_fabric(tmp_path, monkeypatch):
    import helpers
    fft.setup(tmp_path)
    monkeypatch.chdir(tmp_path)
    design = helpers.read_json(fft.DESIGN)
    assert fft.configure_fabric(design, "star") == list(range(8))
    chips = helpers.read_json(design["chiplets"])
    placement = helpers.read_json(design["placement"])
    assert [c["name"] for c in placement["chiplets"]] == ["compute"] * 8 + ["pcie_gateway"]
    assert not placement["interposer_routers"]
    assert chips["pcie_gateway"]["relay"]
    assert chips["pcie_gateway"]["host"]["lanes"] == list(range(8))
    links = helpers.read_json(design["topology"])
    assert len(links) == 8
    for i, link in enumerate(links):
        assert link["ep1"]["outer_id"] == i and link["ep1"]["gty_lanes"] == [0]
        assert link["ep2"]["outer_id"] == 8 and link["ep2"]["gty_lanes"] == [8 + i]
        assert link["gbps_per_direction"] == 16


@pytest.mark.skipif(not (fft.ROOT / fft.SRC / "booksim").exists(), reason="Build BookSim first")
@pytest.mark.parametrize("interleaved", [False, True])
def test_star_replay(tmp_path, monkeypatch, interleaved):
    import csv
    fft.setup(tmp_path)
    monkeypatch.setattr(fft, "ROOT", tmp_path)
    (tmp_path / "fft-replay").mkdir()
    _, arrivals, injected, _ = fft.compact_run(
        tmp_path, 140, fft.pcie_parameters(0.85)[2], 8, 0, results=tmp_path / "results",
        topology="star", interleaved=interleaved, animation=True)
    assert len(arrivals) == 2944
    with (tmp_path / "fft-replay/fft_packets.csv").open() as stream:
        packets = sorted(csv.DictReader(stream), key=lambda row: int(row["packet"]))
    paths = [[int(h.split("@")[0]) for h in p["router@cycle"].split(" -> ")] for p in packets]
    expected = [[8, b % 8] for b in range(32) for _ in range(32)]
    expected += [[u % 8, 8, q % 8] for u in range(32) for q in range(32) if u % 8 != q % 8]
    expected += [[b % 8, 8] for b in range(32) for _ in range(32)]
    assert paths == expected
    order = [paths[i][-1] for i in sorted(range(1024), key=injected.__getitem__)]
    assert order == (list(range(8)) * 128 if interleaved else [p[-1] for p in paths[:1024]])


@pytest.mark.parametrize("layout,cores,routers", [("star", 32, None), ("star", 8, 2), ("full", 8, None)])
def test_invalid_star_options(layout, cores, routers):
    with pytest.raises(ValueError):
        fft.resolve_cores(layout, cores, routers)
