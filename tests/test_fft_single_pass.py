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
