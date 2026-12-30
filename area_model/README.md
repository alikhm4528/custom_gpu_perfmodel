# Area of one FFT core and its 16 Gb/s PHY

Open [core-area.html](core-area.html) in a browser. The default estimate covers **one of 24 compute cores**, its private memory and one local transmitter/receiver pair. It excludes the router endpoint and the other 23 cores.

| Area in mm² | 28 nm | 45 nm |
|---|---:|---:|
| Eight FP16 lanes | 0.0221 | 0.0396 |
| Eight dedicated INT32 units | 0.1552 | 0.2774 |
| Control logic | 0.8702 | 1.5553 |
| Placement allowance at 70% utilization | 0.4490 | 0.8024 |
| Register files | 0.0813 | 0.1452 |
| 16 KiB SRAM cache | 0.0674 | 0.1284 |
| **Core only** | **1.6452** | **2.9484** |
| One 16 Gb/s PHY | 0.2720 (assumed) | 0.2720 |
| **Per-core total** | **1.9172** | **3.2204** |

Totals use unrounded values. The saved `dual12` run used 500 MHz, eight concurrent butterflies and a 25 Gb/s link. This area estimate uses a 16 Gb/s link. Changing the calculator leaves the simulation unchanged.

## Where the logic density comes from

Logic density measures how many million transistors fit in 1 mm² of standard cells. The calculator divides the estimated transistor count in millions by this density to get cell area in mm².

Minghui Yin et al., [*Power, performance, and area evaluation across 180nm-28nm technology nodes based on benchmark circuits*](https://doi.org/10.1587/elex.21.20240194), *IEICE Electronics Express*, 21(9), 2024. See [Table IV, page 5](https://www.jstage.jst.go.jp/article/elex/21/9/21_21.20240194/_pdf/-char/ja#page=5) for the source values.

- **28 nm** uses the published 9,157,509 transistors/mm², rounded to **9.158 million/mm²**.
- **45 nm** is absent from the table. It lies one fifth of the way from 40 to 65 nm. Linear interpolation gives 5.655164 + 0.2 × (3.000000 − 5.655164) ≈ **5.124 million/mm²**.

These densities come from standard-cell layouts. The space needed to route this FFT core depends on its floorplan and connections.

## How logic and placement are estimated

### Control logic

The calculator uses the generic value from [LLMCompass, lines 33–38](https://github.com/PrincetonUniversity/LLMCompass/blob/main/cost_model/cost_model.py#L33-L38). The source lists three estimates for control transistors per lane.

| Reference | Transistors per lane |
|---|---:|
| NVIDIA A100 | 725,650 |
| AMD MI210 | 1,534,500 |
| **Generic value used here** | **996,200** |

The **Control** field uses millions of transistors per lane, so its default is **0.9962**. For eight lanes, 8 × 996,200 = **7,969,600 transistors**. At 28 nm with a logic multiplier of 1, this gives 7.9696 ÷ 9.158 = **0.8702 mm²** before placement. This GPU-based estimate may overstate the area of a dedicated FFT controller, especially if lanes share control circuitry.

### Arithmetic and placement

LLMCompass estimates about 25,344 transistors per FP16 unit. Each of the eight SIMD lanes has one FP16 unit and one dedicated INT32 unit. A four-byte complex sample alone cannot establish arithmetic precision.

[LLMCompass](https://github.com/PrincetonUniversity/LLMCompass/blob/main/cost_model/cost_model.py#L32) assigns 177,690 transistors per INT32 unit. Eight add 1,421,520 transistors plus placement space. Control scales with SIMD lane count because the model assumes each lane shares instruction control across its FP and integer units. Any extra scheduling, selection or register ports need a separate estimate.

Together, arithmetic and control account for about 9.594 million transistors. The calculator applies two independent settings.

1. **Logic multiplier** scales the arithmetic and control cell area. At the default 1.0, the cells occupy about 9.59387 ÷ 9.158 ≈ **1.04759 mm²**.
2. **Core placement utilization** sets the fraction of the logic region occupied by cells. At 70%, the region needs 1.04759 ÷ 0.70 ≈ **1.497 mm²**. The calculator shows the extra **0.449 mm²** separately. Set 100% to remove this allowance.

Neither setting changes the register files, cache, PHY or manually entered **Other core area**. Clock frequency changes the throughput estimate only.

## Memory and interfaces

- **Register files** use the EMPIRE equation in LLMCompass. It estimates area from register count, width and ports, then scales from 90 nm by the density ratio. The example assumes eight files of 32 registers × 32 bits, each with two read ports and one write port.
- **SRAM** uses capacity in bits × bitcell area ÷ array efficiency. The 16 KiB cache contains 131,072 bits. TSMC reports [0.127 µm² at 28 nm](https://pr.tsmc.com/schinese/news/1556) and [0.242 µm² at 45 nm](https://research.tsmc.com/page/logic/18.html). The 24.7% efficiency from LLMCompass accounts for array overhead. Revisit it when changing capacity, banking or ports.
- **PHY** uses [IBM’s 45 nm SOI transceiver](https://research.ibm.com/publications/a-16-gbs-backplane-transceiver-with-12-tap-current-integrating-dfe-and-dynamic-adaptation-of-voltage-offset-and-timing-driftsin-45-nm-soi-cmos-technology) dimensions of 850 × 320 µm, or 0.272 mm². The 28 nm estimate borrows this value. Count each physical lane once. If a selected macro lacks a footprint, its total shows **Pending**.
- **Other hardware** such as a DDR3 controller, separate PLL or regulator adds area only when entered. Avoid counting circuitry already included in the PHY.

## How much to trust the result

**The default ±50% tolerance applies to the per-core total**, including the PHY and all selected macros. The lower and upper estimates are 0.5 and 1.5 times that total. This is a planning scenario with no validated confidence level. Control logic is the largest estimate and uses a general-purpose GPU assumption. Check it first against a synthesized FFT design. Use placement and routing to verify that the chosen utilization works at the target clock.
