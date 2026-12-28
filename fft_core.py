"""Configurable operation-count estimate for one block on one FFT core."""
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, isfinite


@dataclass(frozen=True)
class Core:
    mhz: float = 500
    parallel: int = 8
    real_mults: int = 4
    real_adds: int = 3
    mul_cycles: int = 1
    add_cycles: int = 1
    butterfly_cycles: int | None = None
    butterflies_per_stage: int | None = None

    def __post_init__(self):
        if not isfinite(self.mhz) or self.mhz <= 0:
            raise ValueError("Core frequency must be positive and finite")
        if min(self.real_mults, self.real_adds, self.mul_cycles, self.add_cycles) < 0:
            raise ValueError("Operation counts and costs cannot be negative")
        if self.parallel < 1 or self.cost < 1:
            raise ValueError("Parallelism and cycles per butterfly must be positive")
        if self.butterflies_per_stage is not None and self.butterflies_per_stage < 1:
            raise ValueError("Butterflies per stage must be positive")

    @property
    def cost(self):
        if self.butterfly_cycles is not None:
            return self.butterfly_cycles
        return self.real_mults * self.mul_cycles + self.real_adds * self.add_cycles

    def block(self, size, network_mhz):
        """Finish each FFT level before issuing the next level's butterflies."""
        if size < 2 or size & (size - 1):
            raise ValueError("M must be a power of two >= 2")
        levels = size.bit_length() - 1
        work = self.butterflies_per_stage or size
        batches = (work + self.parallel - 1) // self.parallel
        cycles = levels * batches * self.cost
        delay = ceil(cycles * Fraction(str(network_mhz)) / Fraction(str(self.mhz)))
        return levels * work, cycles, delay

