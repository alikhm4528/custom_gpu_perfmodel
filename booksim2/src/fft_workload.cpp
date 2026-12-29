#include "fft_workload.hpp"
#include <algorithm>
#include <stdexcept>
#include <nlohmann/json.hpp>

FftWorkload::FftWorkload(std::istream &description, ReadyPackets &ready)
    : queues(ready), packets("packets.csv"), timings("blocks.csv")
{
    nlohmann::json spec;
    description >> spec;
    if (spec.value("animation", false)) {
        routes.open("replay.csv");
        departures.open("departures.txt");
        if (!routes || !departures)
            throw std::runtime_error("Cannot open FFT replay outputs");
        routes << "packet,phase,source,destination,injected,router@cycle,arrived,latency_cycles\n";
    }
    transforms = spec.value("transforms", 1);
    if (transforms < 1 || transforms > 2)
        throw std::runtime_error("Expected one or two transforms");
    firstSize = spec.at("first_size");
    secondSize = spec.at("second_size");
    firstDelay = spec.at("first_delay");
    secondDelay = spec.at("second_delay");
    const long long num = spec.at("period_num");
    const long long den = spec.at("period_den");
    gateway = spec.value("gateway", 32);
    if (gateway != 8 && gateway != 32)
        throw std::runtime_error("Unknown FFT gateway");
    if (spec.contains("active_nodes"))
        physical = spec.at("active_nodes").get<std::vector<int>>();
    else
        for (int i = 0; i < gateway; ++i) physical.push_back(i);
    cores = physical.size();
    bool used[maxCores] = {};
    if (cores != gateway && !(gateway == 32 && cores == 16))
        throw std::runtime_error("Invalid active core count for FFT gateway");
    for (int node : physical) {
        if (node < 0 || node >= gateway || used[node])
            throw std::runtime_error("Invalid active core list");
        used[node] = true;
    }
    auto validSize = [this](int value) {
        return value >= cores && value <= 16384 && !(value & (value - 1));
    };
    if (!validSize(firstSize) || !validSize(secondSize) || firstDelay < 0 || secondDelay < 0 ||
        num < 0 || den <= 0 || !packets || !timings)
        throw std::runtime_error("Invalid FFT workload or output path");
    inputs = firstSize * secondSize;
    remotePerBlock = firstSize - firstSize / cores;
    outputBase = inputs + secondSize * remotePerBlock;
    packetsPerFFT = outputBase + inputs;
    blocksPerFFT = firstSize + secondSize;
    for (int frame = 0; frame < transforms; ++frame) {
        blocks.insert(blocks.end(), secondSize, Block{firstSize, 0});
        blocks.insert(blocks.end(), firstSize, Block{secondSize, 0});
    }
    for (int core = 0; core < cores; ++core)
        next[core] = core;
    packets << "packet,injected,arrived\n";
    if (transforms > 1) timings << "fft,";
    timings << "phase,block,core,start,finish\n";
    const auto order = spec.value("ingress_order", std::vector<int>{});
    if (!order.empty()) {
        auto sorted = order;
        std::sort(sorted.begin(), sorted.end());
        if (sorted.size() != physical.size())
            throw std::runtime_error("Expected one ingress slot per core");
        for (int i = 0; i < cores; ++i)
            if (sorted[i] != i)
                throw std::runtime_error("Invalid ingress permutation");
    }
    long nextSlot = 0;
    const bool buffered = spec.value("buffered", false);
    for (int frame = 0; frame < transforms; ++frame) {
        for (int sample = 0; sample < inputs; ++sample) {
            // Buffered runs measure network time from the first full buffer.
            const int sent = frame * inputs + (buffered ? 0 : sample + 1);
            auto time = (static_cast<__int128>(sent) * num + den - 1) / den;
            int id = sample;
            long release = static_cast<long>(time);
            if (!order.empty()) {
                // Keep logical packet IDs and barriers fixed. Each group of
                // active blocks streams one sample per core before the next row.
                int row = sample / cores;
                int block = row / firstSize * cores + order[sample % cores];
                id = block * firstSize + row % firstSize;
                // One gateway injection per tick. Equal PCIe timestamps
                // would otherwise be sorted by packet ID, losing host order.
                release = std::max(release, nextSlot);
                nextSlot = release + 1;
            }
            queues[gateway].emplace(release, frame * packetsPerFFT + id);
        }
    }
}

// Each group skips one local transfer. Reinsert the
// skipped local column to recover the absolute target block number.
int FftWorkload::target(int id) const {
    const int owner = ((id - inputs) / remotePerBlock) % cores;
    const int offset = (id - inputs) % remotePerBlock;
    const int column = offset % (cores - 1);
    return offset / (cores - 1) * cores + column + (column >= owner);
}

int FftWorkload::destination(int id) const {
    id %= packetsPerFFT;
    if (id < inputs) return physical[(id / firstSize) % cores];
    if (id < outputBase) return physical[target(id) % cores];
    return gateway;
}

void FftWorkload::receive(int block, long cycle) {
    auto &state = blocks.at(block);
    state.ready = std::max(state.ready, cycle);
    if (--state.remaining < 0)
        throw std::runtime_error("Duplicate FFT input");
}

void FftWorkload::runReady(int owner) {
    // Serialize blocks in per-core order across both passes. Timestamped
    // queue entries cannot inject until computation and output streaming permit.
    while (next[owner] < transforms * blocksPerFFT && blocks[next[owner]].remaining == 0) {
        const int index = next[owner];
        next[owner] += cores;
        const long start = std::max(blocks[index].ready, freeAt[owner]);
        const int frame = index / blocksPerFFT;
        const int local = index % blocksPerFFT;
        const int base = frame * packetsPerFFT;
        const bool first = local < secondSize;
        const long finish = freeAt[owner] = start + (first ? firstDelay : secondDelay);
        const int block = first ? local : local - secondSize;
        if (transforms > 1) timings << frame + 1 << ',';
        timings << (first ? 1 : 2) << ',' << block << ',' << physical[owner] << ','
                << start << ',' << finish << '\n';
        if (first) {
            int id = base + inputs + block * remotePerBlock;
            for (int q = 0; q < firstSize; ++q) {
                if (q % cores == owner)
                    receive(frame * blocksPerFFT + secondSize + q, finish + q);
                else
                    queues[physical[owner]].emplace(finish + q, id++);
            }
        } else {
            for (int j = 0; j < secondSize; ++j)
                queues[physical[owner]].emplace(finish + j, base + outputBase + block * secondSize + j);
        }
    }
}

void FftWorkload::recordHop(int id, int router, long cycle, bool leaving) {
    if (!routes.is_open()) return;
    auto &hops = activeRoutes[id];
    if (leaving) {
        if (hops.empty() || hops.back().router != router || hops.back().leave >= 0)
            throw std::runtime_error("Unexpected FFT packet departure");
        hops.back().leave = cycle;
    } else {
        hops.push_back({router, cycle, -1});
    }
}

void FftWorkload::retire(int id, long injected, long cycle) {
    packets << id << ',' << injected << ',' << cycle << '\n';
    const int local = id % packetsPerFFT;
    if (routes.is_open()) {
        const auto &hops = activeRoutes.at(id);
        const char *phase = local < inputs ? "input" : local < outputBase ? "exchange" : "output";
        routes << id << ',' << phase << ',' << hops.front().router << ','
               << destination(id) << ',' << injected << ',';
        departures << id;
        for (size_t i = 0; i < hops.size(); ++i) {
            const auto &hop = hops[i];
            if (hop.leave < hop.enter)
                throw std::runtime_error("Missing FFT packet departure");
            if (i) routes << " -> ";
            routes << hop.router << '@' << hop.enter;
            departures << ' ' << hop.leave;
        }
        routes << ',' << cycle << ',' << cycle - injected << '\n';
        departures << '\n';
        activeRoutes.erase(id);
    }
    if (local >= outputBase) return;
    const int block = (id / packetsPerFFT) * blocksPerFFT +
                      (local < inputs ? local / firstSize : secondSize + target(local));
    receive(block, cycle);
    if (!blocks[block].remaining) runReady(block % cores);
}

