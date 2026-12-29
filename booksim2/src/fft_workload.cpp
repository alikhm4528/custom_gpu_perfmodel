#include "fft_workload.hpp"
#include "flitchannel.hpp"
#include <algorithm>
#include <cmath>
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
    if (spec.contains("memory")) {
        const auto &settings = spec.at("memory");
        latency = settings.at("latency_cycles");
        cyclesPerByte = settings.at("cycles_per_byte");
        if (!(latency >= 0 && cyclesPerByte > 0))
            throw std::runtime_error("Invalid DDR timing");
        for (int phase = 0; phase < 2; ++phase) {
            plan[phase] = settings.at("plans").at(phase).get<std::vector<int>>();
            if (plan[phase].empty())
                throw std::runtime_error("Empty FFT cache plan");
        }
        rxCapacity = settings.at("settings").value("rx_buffer_samples", 0);
        if (rxCapacity < 0) throw std::runtime_error("Invalid receive buffer capacity");
        memory.resize(cores);
        // Four adjacent 4-byte samples form one x16 DDR3 BL8 store.
        received.resize(static_cast<size_t>(transforms) * 2 * inputs / 4);
    }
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

long FftWorkload::transfer(int owner, long cycle, int bytes) {
    // Independent DMA stores can pipeline command latency. Reads and dirty
    // evictions block the core until the last beat of the transfer.
    auto &bus = memory[owner].busFree;
    bus = std::max(bus, cycle + latency) + bytes * cyclesPerByte;
    return static_cast<long>(std::ceil(bus));
}

void FftWorkload::attachReceivers(const std::vector<FlitChannel *> &channels,
                                  std::function<long()> clock) {
    if (memory.empty()) return;
    for (int owner = 0; owner < cores; ++owner) {
        channels.at(physical[owner])->SetAdmission([this, owner, clock]() {
            return reserve(owner, clock(), true);
        });
    }
}

void FftWorkload::Receiver::release(long cycle) {
    while (!completions.empty() && completions.front().first <= cycle) {
        used -= completions.front().second;
        completions.pop();
    }
}

long FftWorkload::flush(int owner, Receiver::Groups::iterator group, long cycle) {
    auto &rx = memory[owner].rx;
    const long done = transfer(owner, cycle, 16);
    rx.completions.emplace(done, group->second);
    if (group->second < 4) ++rx.partialWrites;
    rx.pending.erase(group->first);
    rx.groups.erase(group);
    return done;
}

bool FftWorkload::reserve(int owner, long cycle, bool network) {
    auto &state = memory[owner];
    auto &rx = state.rx;
    rx.release(cycle);
    if (rxCapacity && rx.used >= rxCapacity) {
        if (network) ++rx.blocked;
        // The missing partners may be behind the stalled flit. Issue an
        // oldest-first masked burst when the bus has space for its data.
        if (!rx.groups.empty() && state.busFree <= cycle + latency) {
            flush(owner, rx.groups.begin(), cycle);
            ++rx.extraWrites;
        }
        return false;
    }
    ++rx.admitted;
    rx.peak = std::max(rx.peak, ++rx.used);
    return true;
}

void FftWorkload::reportReceivers(long cycle) {
    if (memory.empty()) return;
    nlohmann::json rows;
    for (int owner = 0; owner < cores; ++owner) {
        auto &rx = memory[owner].rx;
        rx.release(cycle);
        if (rx.used || !rx.groups.empty() || !rx.completions.empty() ||
            rx.admitted != 2L * inputs * transforms / cores)
            throw std::runtime_error("Incomplete FFT receive buffer drain");
        rows.push_back({{"core", physical[owner]}, {"rx_peak_samples", rx.peak},
                        {"rx_blocked_cycles", rx.blocked}, {"rx_admitted_samples", rx.admitted},
                        {"rx_partial_writes", rx.partialWrites}, {"rx_extra_writes", rx.extraWrites}});
    }
    std::ofstream out("receivers.json");
    out << rows;
    if (!out) throw std::runtime_error("Cannot write FFT receive counters");
}

void FftWorkload::store(int index, int sample, long cycle) {
    const int block = index % blocksPerFFT;
    const int base = index / blocksPerFFT * (2 * inputs);
    const int offset = block < secondSize ? block * firstSize
                       : inputs + (block - secondSize) * secondSize;
    const int key = (base + offset + sample) / 4;
    auto &rx = memory[index % cores].rx;
    auto inserted = rx.pending.emplace(key, rx.groups.end());
    if (inserted.second)
        inserted.first->second = rx.groups.emplace(rx.groups.end(), key, 0);
    auto group = inserted.first->second;
    ++group->second;
    // Always commit the last fragment. Earlier masked writes to this
    // address finish first because all stores use the same ordered bus.
    if (++received.at(key) == 4)
        cycle = flush(index % cores, group, cycle);
    receive(index, cycle);
    if (!blocks[index].remaining) runReady(index % cores);
}

void FftWorkload::advance(long cycle) {
    while (!events.empty() && std::get<0>(events.top()) <= cycle) {
        auto [when, index, sample] = events.top();
        events.pop();
        if (sample < 0) resume(index, when);
        else if (reserve(index % cores, when, false)) store(index, sample, when);
        else events.emplace(when + 1, index, sample);
    }
}

void FftWorkload::resume(int index, long cycle) {
    const int owner = index % cores;
    auto &state = memory[owner];
    const auto &steps = plan[index % blocksPerFFT >= secondSize];
    if (state.step < steps.size()) {
        const int op = steps[state.step++];
        const long done = op < 0 ? transfer(owner, cycle, -op) : cycle + op;
        events.emplace(done, index, -1);
        return;
    }
    state.running = false;
    freeAt[owner] = cycle;
    emit(index, state.start, cycle);
    runReady(owner);
}

void FftWorkload::runReady(int owner) {
    if (!memory.empty() && memory[owner].running) return;
    while (next[owner] < transforms * blocksPerFFT && blocks[next[owner]].remaining == 0) {
        const int index = next[owner];
        next[owner] += cores;
        const long start = std::max(blocks[index].ready, freeAt[owner]);
        if (!memory.empty()) {
            auto &state = memory[owner];
            state.running = true;
            state.start = start;
            state.step = 0;
            events.emplace(start, index, -1);
            return;
        }
        const bool first = index % blocksPerFFT < secondSize;
        freeAt[owner] = start + (first ? firstDelay : secondDelay);
        emit(index, start, freeAt[owner]);
    }
}

void FftWorkload::emit(int index, long start, long finish) {
    const int owner = index % cores;
    const int frame = index / blocksPerFFT;
    const int local = index % blocksPerFFT;
    const int base = frame * packetsPerFFT;
    const bool first = local < secondSize;
    const int block = first ? local : local - secondSize;
    if (transforms > 1) timings << frame + 1 << ',';
    timings << (first ? 1 : 2) << ',' << block << ',' << physical[owner] << ','
            << start << ',' << finish << '\n';
    if (first) {
        int id = base + inputs + block * remotePerBlock;
        for (int q = 0; q < firstSize; ++q) {
            if (q % cores == owner) {
                const int dst = frame * blocksPerFFT + secondSize + q;
                if (memory.empty()) receive(dst, finish + q);
                else events.emplace(finish + q, dst, block);
            } else
                queues[physical[owner]].emplace(finish + q, id++);
        }
    } else {
        for (int j = 0; j < secondSize; ++j)
            queues[physical[owner]].emplace(finish + j, base + outputBase + block * secondSize + j);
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
    if (!memory.empty()) {
        const int sample = local < inputs ? local % firstSize : (local - inputs) / remotePerBlock;
        store(block, sample, cycle);
        return;
    }
    receive(block, cycle);
    if (!blocks[block].remaining) runReady(block % cores);
}

