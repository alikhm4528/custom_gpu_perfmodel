"""Generate a RapidChiplet trace for two FFT stages with a chiplet exchange.

Example: python generate_fft_packets.py --M 64 --blocks 64 --P 32
Chiplets 0..P-1 each have one core. Chiplet P is the PCIe endpoint.
All inputs queue at P at cycle zero. Routes come from the RapidChiplet design.
Sample b*M+j goes from block b to block j. Local results stay on chip.
Each network transfer gets a unique packet ID. BookSim enforces input arrival dependencies,
but output timestamps are absolute estimates, even when inputs arrive late.
"""
import argparse
import json
from fractions import Fraction
from pathlib import Path
from tempfile import NamedTemporaryFile


def packet(pid, cycle, src, dst, flits, successors):
    return {
        "id": pid,
        "injection_cycle": cycle,
        "source_chiplet": src,
        "source_unit": 0,
        "destination_chiplet": dst,
        "destination_unit": 0,
        "size_in_flits": flits,
        "reverse_dependencies": successors,
    }


def generate_packets(M=32, blocks=None, P=32, mapping="cyclic", ingress_order="block_first",
                     compute_cycles=0, include_egress=True, pcie_lanes=16,
                     pcie_efficiency=0.85, clk_mhz=500, bytes_per_sample=4, flit_bytes=16,
                     independent=False, pcie_paced=False):
    """Yield inputs, remote intermediate samples, and final results."""
    if blocks is None:
        blocks = M
    if min(M, blocks, P, bytes_per_sample, flit_bytes) < 1 or compute_cycles < 0:
        raise ValueError("Sizes and counts must be positive and compute cycles nonnegative")
    if mapping not in ("cyclic", "contiguous") or ingress_order not in ("block_first", "natural"):
        raise ValueError("Invalid mapping or ingress order")
    if pcie_lanes not in (4, 8, 16) or not 0 < pcie_efficiency <= 1 or not clk_mhz > 0:
        raise ValueError("Invalid PCIe or clock parameters")

    io = P
    total = blocks * M
    flits = (bytes_per_sample + flit_bytes - 1) // flit_bytes
    period = (Fraction(str(clk_mhz)) * bytes_per_sample
              / (985 * pcie_lanes * Fraction(str(pcie_efficiency))))
    owners = [b % P if mapping == "cyclic" else b * P // blocks for b in range(blocks)]
    if not independent and blocks != M:
        raise ValueError("Two stages require M blocks. Use --independent for separate jobs.")

    ready = [0] * blocks
    inputs = []
    port_free = 0
    for pid in range(total):
        block = pid // M if ingress_order == "block_first" else pid % blocks
        cycle = 0
        if pcie_paced:
            cycle = ((pid + 1) * period.numerator - 1) // period.denominator
        port_free = max(port_free, cycle) + flits
        ready[block] = port_free
        inputs.append((block, cycle))

    core_free = [0] * P

    def schedule_stage(arrivals):
        first_outputs = []
        for block, owner in enumerate(owners):
            start = max(arrivals[block], core_free[owner])
            core_free[owner] = start + M
            first_outputs.append(start + compute_cycles)
        return first_outputs

    first_outputs = schedule_stage(ready)
    # Number remote transfers in source-block then sample order, skipping
    # local copies. Every input of a block releases the same successors.
    successors = [[] for _ in owners]
    transfers = []
    if not independent:
        second_ready = [0] * M
        port_free = [0] * P
        for block, src in enumerate(owners):
            for sample, dst in enumerate(owners):
                available = first_outputs[block] + sample
                if src != dst:
                    successors[block].append(total + len(transfers))
                    transfers.append((src, sample, available))
                    port_free[src] = max(port_free[src], available) + flits
                    available = port_free[src]
                second_ready[sample] = max(second_ready[sample], available)
        first_outputs = schedule_stage(second_ready)

    output_base = total + len(transfers)
    outputs = []
    for block in range(blocks):
        first = output_base + block * M
        outputs.append(list(range(first, first + M)) if include_egress else [])

    # A local sample has no transfer ID. Link its input ancestors directly
    # to the final packets that consume it.
    local_outputs = [[] for _ in range(P)]
    if not independent:
        for block, owner in enumerate(owners):
            local_outputs[owner].extend(outputs[block])
    for block, owner in enumerate(owners):
        successors[block].extend(outputs[block] if independent else local_outputs[owner])

    for pid, (block, cycle) in enumerate(inputs):
        yield packet(pid, cycle, io, owners[block], flits, successors[block])
    for pid, (src, target, cycle) in enumerate(transfers, total):
        yield packet(pid, cycle, src, owners[target], flits, outputs[target])
    for block, owner in enumerate(owners):
        for sample, pid in enumerate(outputs[block]):
            yield packet(pid, first_outputs[block] + sample, owner, io, flits, [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--M", type=int, default=32, help="Points per FFT")
    parser.add_argument("--blocks", type=int, help="Number of FFT jobs (default M)")
    parser.add_argument("--P", type=int, default=32, help="Compute chiplets (default 32)")
    parser.add_argument("--independent", action="store_true", help="Run one stage without exchange")
    parser.add_argument("--pcie-paced", action="store_true", help="Pace inputs instead of queuing all at cycle 0")
    parser.add_argument("--mapping", choices=["cyclic", "contiguous"], default="cyclic")
    parser.add_argument("--ingress-order", choices=["block_first", "natural"], default="block_first")
    parser.add_argument("--compute-cycles", type=int, default=0, help="Estimated cycles to first result per stage (default 0)")
    parser.add_argument("--include-egress", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--pcie-lanes", type=int, choices=[4, 8, 16], default=16)
    parser.add_argument("--pcie-efficiency", type=float, default=0.85)
    parser.add_argument("--clk-mhz", type=float, default=500)
    parser.add_argument("--bytes-per-sample", type=int, default=4)
    parser.add_argument("--flit-bytes", type=int, default=16)
    parser.add_argument("--output", type=Path, default=Path("inputs/traces/fft_jobs.json"))
    args = vars(parser.parse_args())
    output = args.pop("output")
    output.parent.mkdir(parents=True, exist_ok=True)
    # Stream large traces and publish only after the last packet is written.
    with NamedTemporaryFile("w", dir=output.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        with temporary.open("w") as stream:
            stream.write("[\n")
            for count, entry in enumerate(generate_packets(**args), 1):
                if count > 1:
                    stream.write(",\n")
                stream.write(json.dumps(entry))
            stream.write("\n]\n")
        temporary.replace(output)
    except ValueError as error:
        parser.error(str(error))
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Wrote {count} packets to {output}")


if __name__ == "__main__":
    main()
