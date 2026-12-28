import json
import subprocess
import sys

import pytest

import generate_fft_packets as fft
import validation


def test_default_trace(tmp_path, capsys):
    output = tmp_path / "jobs.json"
    subprocess.run([sys.executable, fft.__file__, "--output", output], check=True)
    trace = json.loads(output.read_text())
    validation.validate_trace({
        "design": {}, "validate": True, "verbose": False, "trace": trace,
        "placement": {"chiplets": [{"name": "endpoint"}] * 33},
        "chiplets": {"endpoint": {"unit_count": 1}},
    })
    assert "VALIDATION ERROR" not in capsys.readouterr().out
    assert len(trace) == 3040
    predecessors = [set() for _ in trace]
    for pid, entry in enumerate(trace):
        assert entry["id"] == pid
        for child in entry["reverse_dependencies"]:
            assert pid < child < len(trace)
            predecessors[child].add(pid)

    for pid, entry in enumerate(trace[:1024]):
        assert entry["source_chiplet"] == 32
        assert entry["destination_chiplet"] == pid // 32
        assert entry["injection_cycle"] == 0

    incoming = [set() for _ in range(32)]
    pid = 1024
    for sample in range(1024):
        src, dst = divmod(sample, 32)
        if src == dst:
            continue
        assert trace[pid]["source_chiplet"] == src
        assert trace[pid]["destination_chiplet"] == dst
        assert predecessors[pid] == set(range(src * 32, src * 32 + 32))
        incoming[dst].add(pid)
        pid += 1

    for pid in range(2016, 3040):
        src = (pid - 2016) // 32
        assert trace[pid]["source_chiplet"] == src
        assert trace[pid]["destination_chiplet"] == 32
        assert len(incoming[src]) == 31
        assert predecessors[pid] == incoming[src] | set(range(src * 32, src * 32 + 32))


def test_stage_delays():
    trace = list(fft.generate_packets(M=2, P=2, compute_cycles=7))
    # First results at 9 and 11. The local outputs arrive at 9 and 12.
    assert [p["injection_cycle"] for p in trace[4:]] == [10, 11, 19, 20, 19, 20]


@pytest.mark.parametrize("mapping", ["cyclic", "contiguous"])
def test_multiple_blocks_per_core(mapping):
    trace = list(fft.generate_packets(M=4, P=2, mapping=mapping, include_egress=False))
    assert len(trace) == 16 + 8
    for entry in trace[16:]:
        assert {entry["source_chiplet"], entry["destination_chiplet"]} == {0, 1}
        assert entry["reverse_dependencies"] == []


@pytest.mark.parametrize("mapping,owners", [("cyclic", [0, 1, 0]), ("contiguous", [0, 0, 1])])
def test_interleaved_jobs(mapping, owners):
    trace = list(fft.generate_packets(M=4, blocks=3, independent=True, P=2, mapping=mapping,
                                      ingress_order="natural", compute_cycles=7))
    free = [0, 0]
    for block, owner in enumerate(owners):
        first = 12 + block * 4
        for entry in trace[block:12:3]:
            assert entry["destination_chiplet"] == owner
            assert entry["reverse_dependencies"] == list(range(first, first + 4))
        start = max(10 + block, free[owner])
        assert trace[first]["injection_cycle"] == start + 7
        free[owner] = start + 4


def test_input_only():
    trace = list(fft.generate_packets(M=8, blocks=2, P=2, include_egress=False,
                                      independent=True, pcie_paced=True, flit_bytes=2, pcie_lanes=4, clk_mhz=985, pcie_efficiency=0.5))
    assert len(trace) == 16
    assert [p["injection_cycle"] for p in trace] == list(range(1, 32, 2))
    assert all(p["size_in_flits"] == 2 and not p["reverse_dependencies"] for p in trace)
