import csv
import json
import shutil
import subprocess
import sys

import pytest
import run_fft as fft
from fft_utilization import compute_rates, link_rows


def test_rectangular_rates():
    core = fft.Core()
    phases = [(2 * 512, 1024 * 10), (2 * 1024, 512 * 9)]
    rates = compute_rates(core, 8, phases, 500, 2308904)
    assert rates["operations"] == 2 * 524288 * 19 * 7
    assert rates["ideal_gflops_equivalent"] == 32
    assert rates["achieved_gflops_equivalent"] == pytest.approx(32 * 2179072 / 2308904)


def test_configurable_arithmetic():
    core = fft.Core(mhz=1000, parallel=4, real_mults=2, real_adds=1, mul_cycles=2)
    rates = compute_rates(core, 16, [(1, 100)], 500, 1000)
    assert rates["ideal_gflops_equivalent"] == 38.4
    assert rates["achieved_gflops_equivalent"] == 0.15


def test_directional_busy_cycles():
    links = link_rows({(0, 8): (5, 4), (8, 0): (2, 4)}, 100, 8, 10, 0.25)
    assert [r["utilization_pct"] for r in links] == [20, 8, 2.5, 2.5]


@pytest.mark.skipif(not (fft.ROOT / fft.SRC / "booksim").exists(), reason="Build BookSim first")
@pytest.mark.parametrize("args", [
    ["--topology", "star", "--ffts", "2", "--interleaved"],
    ["--active-routers", "2", "--gateway", "buffered"],
    ["--mode", "legacy"],
])
def test_utilization_cli(tmp_path, args):
    for name in ("inputs", "booksim2"):
        (tmp_path / name).symlink_to(fft.ROOT / name)
    for path in fft.ROOT.glob("*.py"):
        shutil.copy(path, tmp_path)
    results = tmp_path / "results"
    results.mkdir()
    result = subprocess.run([sys.executable, "-B", "run_fft.py", "--n", "10", *args],
                            cwd=tmp_path, check=True, text=True, stdout=subprocess.PIPE)
    assert "GFLOP/s equivalent" in result.stdout
    star = "star" in args
    stages = [line.split() for line in result.stdout.splitlines()
              if " -> " in line and " cycles " in line and line.endswith("%")]
    assert len(stages) == (16 if star else 8)
    for i in range(0, len(stages), 8):
        group = stages[i:i + 8]
        assert group[-1][:3] == ["Host", "to", "host"]
        assert group[-1][-1] == "100.00%"
        total = int(group[-1][-3])
        for row in group:
            assert row[-1] == f"{int(row[-3]) / total:.2%}"
    prefix = "fft_pair" if star else "fft"
    summary = json.loads((results / f"{prefix}_performance.json").read_text())
    with (results / f"{prefix}_cores.csv").open() as stream:
        cores = list(csv.DictReader(stream))
    with (results / f"{prefix}_links.csv").open() as stream:
        links = list(csv.DictReader(stream))
    assert len(links) == (18 if star else 86)
    assert len(cores) == (8 if star else 32)
    assert summary["peak_percent"] == pytest.approx(summary["mean_active_core_pct"])
    assert all(0 <= float(row["utilization_pct"]) <= 100 for row in cores + links)
    if star:
        assert summary["host_cycles"] == 4057
        assert all(int(row["busy_cycles"]) == 16 * 140 for row in cores)
        # Per direction each core sends/receives 128 host and 112 exchange flits per FFT.
        assert all(int(row["flits"]) == 480 for row in links if row["link"] == "GTY")
    elif "buffered" in args:
        assert summary["active_cores"] == 16
        assert all(int(row["busy_cycles"]) == 0 for row in cores[16:])
        assert all(int(row["flits"]) == 0 for row in links
                   if row["source"] in ("35", "36") or row["destination"] in ("35", "36"))
    else:
        assert summary["host_cycles"] == 2855


@pytest.mark.skipif(not (fft.ROOT / fft.SRC / "booksim").exists(), reason="Build BookSim first")
def test_gty_rate_and_base_latency(tmp_path):
    def run(rate, latency):
        folder = tmp_path / f"{rate}-{latency}"
        folder.mkdir()
        fft.setup(folder)
        _, arrivals, injected, _ = fft.compact_run(
            folder, 140, fft.pcie_parameters(0.85)[2], 8, 0, results=folder / "results",
            topology="dual12", interleaved=True,
            gty=dict(gty_lane_gbps=float(rate), gty_latency_cycles=latency))
        activity = json.loads((folder / "link_activity.json").read_text())
        for src, dst, _, interval in activity:
            lanes = 1 if min(src, dst) < 24 else 2
            assert interval == pytest.approx(max(1, 64 / (rate * lanes)))
        return arrivals[0] - injected[0], max(arrivals)

    baseline, end = run(16, 25)
    # Packet zero crosses two GTY links. PCIe and router timing are unchanged.
    assert run(16, 35)[0] == baseline + 20
    slow, slow_end = run(8, 25)
    assert slow == baseline + 6
    assert slow_end > end
    assert run(25, 25)[1] < run(64 / 3, 25)[1]
    assert run(64, 25)[0] == baseline - 4


@pytest.mark.parametrize("flag,value", [
    ("--gty-lane-gbps", "0"), ("--gty-gbps", "nan"), ("--gty-latency-cycles", "-1"),
])
def test_invalid_gty_options(flag, value):
    result = subprocess.run([sys.executable, "-B", fft.ROOT / "run_fft.py", flag, value],
                            text=True, stderr=subprocess.PIPE)
    assert result.returncode == 2
    assert "--gty-" in result.stderr
