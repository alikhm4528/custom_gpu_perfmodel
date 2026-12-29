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
