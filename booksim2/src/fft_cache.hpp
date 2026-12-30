#ifndef FFT_CACHE_HPP
#define FFT_CACHE_HPP

#include <algorithm>
#include <cmath>
#include <list>
#include <stdexcept>
#include <unordered_map>

// One blocking, fully associative cache per FFT core. Each block has a
// disjoint working set. Counters persist across blocks and transforms.
class FftCache {
public:
    struct Config {
        int kib, lineBytes, prefetch, portCycles, portBytes;
        double networkMHz, coreMHz;
        void validate() const {
            if (lineBytes < 16 || (lineBytes & (lineBytes - 1)) ||
                1024L * kib < 2L * lineBytes || prefetch < 1 ||
                portCycles < 1 || portBytes < 1 || !(networkMHz > 0 && coreMHz > 0))
                throw std::runtime_error("Invalid FFT cache configuration");
        }
    };
    struct Counters {
        long hits = 0, misses = 0, reads = 0, writebacks = 0;
        long readBytes = 0, writeBytes = 0, sramStalls = 0, dramStalls = 0;
    } stats;
    enum class Kind { Read, Write, Local, Done };
    struct Operation {
        Kind kind;
        long amount; // DDR bytes or local network cycles
    };

    void begin(const Config &config, int size, int delay) {
        lru.clear();
        resident.clear();
        arithmetic = delay;
        levels = 0;
        for (int n = size; n > 1; n >>= 1) ++levels;
        line = std::min(config.lineBytes, size * 4);
        lines = size * 4 / line;
        capacity = std::min<long>(1024L * config.kib / line, 2 * lines);
        prefetch = std::min(config.prefetch, capacity / 2);
        const int beats = 1 + (size * 4 - 1) / config.portBytes;
        portTime = std::ceil((beats - 1) * config.networkMHz / config.coreMHz);
        latency = std::ceil(2.0 * config.portCycles * config.networkMHz / config.coreMHz);
        stage = cursor = pending = 0;
        filling = false;
    }

    // Called at block start and on completion of the preceding operation.
    // Hits use the stage's pipelined SRAM budget. A dirty victim suspends
    // the current miss until the writeback finishes on the shared DDR bus.
    Operation next() {
        if (stage == levels) return {Kind::Done, 0};
        while (cursor < lines) {
            const int key = demand();
            if (filling) {
                for (int i = 0; i < pending; ++i) {
                    lru.push_back(key + i);
                    resident.emplace(key + i, Entry{std::prev(lru.end()), false});
                }
                pending = 0;
                filling = false;
            } else if (!pending) {
                if (resident.count(key)) {
                    ++stats.hits;
                } else {
                    ++stats.misses;
                    pending = 1;
                    while (pending < prefetch && key + pending < lines &&
                           !resident.count(key + pending)) ++pending;
                }
            }
            if (pending) {
                while (int(lru.size()) + pending > capacity) {
                    const int victim = lru.front();
                    const bool dirty = resident.at(victim).dirty;
                    resident.erase(victim);
                    lru.pop_front();
                    if (dirty) {
                        ++stats.writebacks;
                        stats.writeBytes += line;
                        return {Kind::Write, line};
                    }
                }
                filling = true;
                ++stats.reads;
                stats.readBytes += pending * line;
                return {Kind::Read, pending * line};
            }
            auto &entry = resident.at(key);
            lru.splice(lru.end(), lru, entry.position);
            entry.dirty = stage + 1 < levels;
            ++cursor;
        }
        const long work = arithmetic * (stage + 1) / levels - arithmetic * stage / levels;
        const long cycles = latency + std::max(portTime, work);
        stats.sramStalls += cycles - work;
        ++stage;
        cursor = 0;
        return {Kind::Local, cycles};
    }

private:
    // At large radix-2 strides, alternate the two partner lines.
    int demand() const {
        const int stride = (4 << stage) / line;
        if (!stride) return cursor;
        const int base = cursor / (2 * stride) * (2 * stride);
        return base + (cursor - base) / 2 + (cursor % 2) * stride;
    }
    struct Entry { std::list<int>::iterator position; bool dirty; };
    std::list<int> lru;
    std::unordered_map<int, Entry> resident;
    long arithmetic, latency, portTime;
    int levels, line, lines, capacity, prefetch;
    int stage, cursor, pending;
    bool filling;
};

#endif
