#ifndef FFT_WORKLOAD_HPP
#define FFT_WORKLOAD_HPP

#include "fft_cache.hpp"
#include <fstream>
#include <map>
#include <list>
#include <queue>
#include <vector>
#include <unordered_map>
#include <functional>
#include <utility>
#include <tuple>

using PacketTime = std::pair<long, long>; // release cycle, packet ID
using ReadyPackets = std::map<int, std::priority_queue<PacketTime,
                     std::vector<PacketTime>, std::greater<PacketTime>>>;

// Two FFT passes with cyclic ownership and one flit per complex sample.
// Packet IDs follow generate_fft_packets.py, omitting local transfers.
class FftWorkload {
    static constexpr int maxCores = 32;
    int gateway;
    // Schedule by logical core rank, route by physical chip ID.
    int cores;
    std::vector<int> physical;
    struct Block {
        int remaining;
        long ready;
    };
    int firstSize, secondSize, firstDelay, secondDelay;
    int inputs, outputBase;
    std::vector<int> exchangeOffsets;
    int sourceBlock(int id) const;
    int ownerOf(int index) const;
    int owned(int count, int owner) const;
    int transforms, packetsPerFFT, blocksPerFFT;
    std::vector<Block> blocks;
    int next[maxCores];
    long freeAt[maxCores] = {};
    ReadyPackets &queues;
    std::ofstream packets, timings;

    struct Hop { int router; long enter, leave; };
    std::unordered_map<int, std::vector<Hop>> activeRoutes;
    std::ofstream routes, departures;

    // Incoming stores and the cache share a private bus on each core.
    struct Receiver {
        int used = 0, peak = 0;
        long blocked = 0, partialWrites = 0, extraWrites = 0, admitted = 0;
        // Incomplete 16-byte groups in arrival order, indexed by group ID.
        using Groups = std::list<std::pair<int, int>>;
        Groups groups;
        std::unordered_map<int, Groups::iterator> pending;
        std::queue<std::pair<long, int>> completions;
        void release(long cycle);
    };
    int rxCapacity = 0;
    struct Memory {
        Receiver rx;
        double busFree = 0;
        long start = 0;
        FftCache cache;
        bool running = false;
    };
    std::vector<Memory> memory;
    FftCache::Config cacheConfig{};
    double latency = 0, cyclesPerByte = 0;
    std::vector<unsigned char> received;
    // Cycle, block, sample. A sample of -1 resumes the core's cache.
    using Event = std::tuple<long, int, int>;
    std::priority_queue<Event, std::vector<Event>, std::greater<Event>> events;
    long transfer(int owner, long cycle, int bytes);
    long flush(int owner, Receiver::Groups::iterator group, long cycle);
    void store(int index, int sample, long cycle);
    void resume(int index, long cycle);
    void emit(int index, long start, long finish);

    int target(int id) const;
    void receive(int block, long cycle);
    void runReady(int owner);

public:
    FftWorkload(std::istream &description, ReadyPackets &queues);
    void attachReceivers(const std::vector<class FlitChannel *> &channels,
                         std::function<long()> clock);
    bool reserve(int owner, long cycle, bool network);
    void reportReceivers(long cycle);
    int gatewayId() const { return gateway; }
    int count() const { return transforms * packetsPerFFT; }
    int destination(int id) const;
    void recordHop(int id, int router, long cycle, bool leaving);
    void advance(long cycle);
    void retire(int id, long injected, long cycle);
};

#endif
