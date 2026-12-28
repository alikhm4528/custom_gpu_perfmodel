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
    firstSize = spec.at("first_size");
    secondSize = spec.at("second_size");
    firstDelay = spec.at("first_delay");
    secondDelay = spec.at("second_delay");
    const long long num = spec.at("period_num");
    const long long den = spec.at("period_den");
    auto validSize = [](int value) {
        return value >= cores && value <= 16384 && !(value & (value - 1));
    };
    if (!validSize(firstSize) || !validSize(secondSize) || firstDelay < 0 || secondDelay < 0 ||
        num < 0 || den <= 0 || !packets || !timings)
        throw std::runtime_error("Invalid FFT workload or output path");
    inputs = firstSize * secondSize;
    remotePerBlock = firstSize - firstSize / cores;
    outputBase = inputs + secondSize * remotePerBlock;
    blocks.assign(secondSize, Block{firstSize, 0});
    blocks.resize(secondSize + firstSize, Block{secondSize, 0});
    for (int core = 0; core < cores; ++core)
        next[core] = core;
    packets << "packet,injected,arrived\n";
    timings << "phase,block,core,start,finish\n";
    for (int id = 0; id < inputs; ++id) {
        auto time = (static_cast<__int128>(id + 1) * num + den - 1) / den;
        queues[cores].emplace(static_cast<long>(time), id);
    }
}

// Each group of 32 target blocks has 31 network packets. Reinsert the
// skipped local column to recover the absolute target block number.
int FftWorkload::target(int id) const {
    const int owner = ((id - inputs) / remotePerBlock) % cores;
    const int offset = (id - inputs) % remotePerBlock;
    const int column = offset % (cores - 1);
    return offset / (cores - 1) * cores + column + (column >= owner);
}

int FftWorkload::destination(int id) const {
    if (id < inputs) return (id / firstSize) % cores;
    if (id < outputBase) return target(id) % cores;
    return cores;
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
    while (next[owner] < secondSize + firstSize && blocks[next[owner]].remaining == 0) {
        const int index = next[owner];
        next[owner] += cores;
        const long start = std::max(blocks[index].ready, freeAt[owner]);
        const bool first = index < secondSize;
        const long finish = freeAt[owner] = start + (first ? firstDelay : secondDelay);
        const int block = first ? index : index - secondSize;
        timings << (first ? 1 : 2) << ',' << block << ',' << owner << ','
                << start << ',' << finish << '\n';
        if (first) {
            int id = inputs + block * remotePerBlock;
            for (int q = 0; q < firstSize; ++q) {
                if (q % cores == owner)
                    receive(secondSize + q, finish + q);
                else
                    queues[owner].emplace(finish + q, id++);
            }
        } else {
            for (int j = 0; j < secondSize; ++j)
                queues[owner].emplace(finish + j, outputBase + block * secondSize + j);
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
    if (routes.is_open()) {
        const auto &hops = activeRoutes.at(id);
        const char *phase = id < inputs ? "input" : id < outputBase ? "exchange" : "output";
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
    if (id >= outputBase) return;
    const int block = id < inputs ? id / firstSize : secondSize + target(id);
    receive(block, cycle);
    if (!blocks[block].remaining) runReady(block % cores);
}

