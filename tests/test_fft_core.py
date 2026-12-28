import pytest

from fft_core import Core


def test_operation_costs():
    assert Core().block(32, 500) == (160, 140, 140)
    assert Core(parallel=1).block(32, 500) == (160, 1120, 1120)
    assert Core(parallel=4).block(32, 500) == (160, 280, 280)
    assert Core(mul_cycles=2, add_cycles=3).cost == 17
    assert Core(real_mults=2, real_adds=1).cost == 3
    assert Core(butterfly_cycles=9).cost == 9


def test_partial_batches_and_clocks():
    # 11 batches at each of five levels, rounded up to a network edge.
    assert Core(parallel=3, mhz=750).block(32, 500) == (160, 385, 257)
    assert Core(parallel=64).block(32, 500) == (160, 35, 35)
    assert Core(parallel=1, mhz=250).block(64, 500) == (384, 2688, 5376)
    assert Core(parallel=1, butterflies_per_stage=16).block(32, 500) == (80, 560, 560)


@pytest.mark.parametrize("options", [{"parallel": 0}, {"mhz": 0}, {"mul_cycles": -1},
                                     {"butterfly_cycles": 0}, {"butterflies_per_stage": 0}])
def test_invalid_options(options):
    with pytest.raises(ValueError):
        Core(**options)
