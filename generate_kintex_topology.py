"""Generate RapidChiplet inputs for the 5-FPGA fabric from the repo root.

Each relay has an idle endpoint so its PHY widths count in the throughput
proxy. BookSim reads the per-direction rates from the topology. Positions,
dimensions, technology and delays are illustrative. Lane IDs are logical.
"""
from itertools import combinations

import helpers
import rapidchiplet
from generate_routing import generate_routing
from inputs.trace_to_traffic import convert_trace_to_traffic

ROUTERS = range(33, 37)
CLOCK_MHZ = 500
LANE_GBPS = 16


def chip(kind, widths, relay=False):
    # 8x8 tile, 0.125 pitch and 50% power bumps give 2048 data wires.
    # RapidChiplet splits those wires equally between the two directions.
    phys = []
    for port, lanes in enumerate(widths):
        bits = lanes * LANE_GBPS * 1000 / CLOCK_MHZ
        phys.append({"x": 1 + port % 4 * 2, "y": 1 + port // 4 * 3,
                     "fraction_bump_area": 2 * bits / 2048})
    return {"type": kind, "dimensions": {"x": 8, "y": 8}, "phys": phys,
            "fraction_power_bumps": 0.5, "technology": "tech_1", "power": 0,
            "relay": relay, "unit_count": 1, "internal_latency": 3}


def tile(name, x, y):
    return {"name": name, "position": {"x": x, "y": y}, "rotation": 0}


def placement():
    tiles = []
    for x, y in [(0, 0), (60, 0), (0, 60), (60, 60)]:
        for i in range(8):
            tiles.append(tile("compute", x + i % 4 * 10, y + i // 4 * 10))
    tiles.append(tile("pcie_gateway", 45, 35))
    for x, y in [(24, 22), (64, 22), (24, 48), (64, 48)]:
        tiles.append(tile("inner_router", x, y))
    return {"chiplets": tiles, "interposer_routers": []}


def endpoint(node, port, lanes):
    # First eight lanes serve PCIe or compute chips. Bond the remaining pairs.
    first = port if lanes == 1 else 8 + 2 * (port if node == 32 else port - 8)
    return {"type": "chiplet", "outer_id": node, "inner_id": port,
            "gty_lanes": list(range(first, first + lanes))}


def topology():
    links = []

    def connect(a, pa, b, pb, lanes):
        links.append({"ep1": endpoint(a, pa, lanes), "ep2": endpoint(b, pb, lanes),
                      "lanes": lanes, "gbps_per_direction": lanes * LANE_GBPS,
                      "color": "#3776a6" if lanes == 1 else "#bd501e"})

    for group, router in enumerate(ROUTERS):
        for port in range(8):
            connect(group * 8 + port, 0, router, port, 1)
        connect(32, group, router, 8, 2)
    next_port = dict.fromkeys(ROUTERS, 9)
    for a, b in combinations(ROUTERS, 2):
        connect(a, next_port[a], b, next_port[b], 2)
        next_port[a] += 1
        next_port[b] += 1
    return links


def main():
    trace = "inputs/traces/fft_jobs.json"
    traffic = convert_trace_to_traffic(helpers.read_json(trace))
    package = helpers.read_json("inputs/packagings/example_packaging.json")
    package.update(bump_pitch=0.125, non_data_wires=0, link_latency_type="constant",
                   link_latency=1, is_active=False, has_interposer=False)
    chips = {"compute": chip("compute", [1]),
             "pcie_gateway": chip("io", [2] * 4),
             "inner_router": chip("io", [1] * 8 + [2] * 4, relay=True)}
    chips["pcie_gateway"]["host"] = {"pcie_gen": 3, "lanes": list(range(8)),
                                    "raw_gbps_per_direction": 64}
    layout = placement()
    links = topology()
    routes = generate_routing(chips, layout, links, "splif")
    config = helpers.read_json("inputs/booksim_configs/example_booksim_config.json")
    config.update(mode="trace", ignore_cycles=0, channel_width=128,
                  link_clock_mhz=CLOCK_MHZ, link_rates_file="inputs/topologies/kintex_fft.json")
    design = {"design_name": "kintex_fft", "trace": trace, "clock_mhz": CLOCK_MHZ,
              "technologies": "inputs/technologies/example_technologies.json"}
    data = {"chiplets": chips, "placement": layout, "topology": links,
            "packaging": package, "routing_table": routes, "booksim_config": config,
            "traffic_by_unit": traffic,
            "traffic_by_chiplet": helpers.convert_by_unit_traffic_to_by_chiplet_traffic(traffic)}

    lanes = {node: [] for node in range(37)}
    inputs = dict(data, design=design, validate=True, verbose=False)
    bandwidths = rapidchiplet.compute_link_bandwidths(inputs, {})
    for link in links:
        a, b = link["ep1"], link["ep2"]
        for ep in (a, b):
            lanes[ep["outer_id"]].extend(ep["gty_lanes"])
        pair = (("chiplet", a["outer_id"]), ("chiplet", b["outer_id"]))
        assert bandwidths[pair] * CLOCK_MHZ == link["gbps_per_direction"] * 1000
    lanes[32].extend(chips["pcie_gateway"]["host"]["lanes"])
    for node, used in lanes.items():
        assert sorted(used) == list(range(1 if node < 32 else 16))

    for key, value in data.items():
        directory = {"topology": "topologies", "placement": "placements",
                     "packaging": "packagings", "routing_table": "routing_tables",
                     "booksim_config": "booksim_configs"}.get(key, key)
        design[key] = f"inputs/{directory}/kintex_fft.json"
        helpers.write_json(design[key], value)
    helpers.write_json("inputs/designs/kintex_fft.json", design)


if __name__ == "__main__":
    main()
