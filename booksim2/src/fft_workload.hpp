#ifndef FFT_WORKLOAD_HPP
#define FFT_WORKLOAD_HPP

#include <fstream>
#include <map>
#include <queue>
#include <vector>
#include <unordered_map>
#include <functional>
#include <utility>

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
    int inputs, remotePerBlock, outputBase;
    int transforms, packetsPerFFT, blocksPerFFT;
    std::vector<Block> blocks;
    int next[maxCores];
    long freeAt[maxCores] = {};
    ReadyPackets &queues;
    std::ofstream packets, timings;

    struct Hop { int router; long enter, leave; };
    std::unordered_map<int, std::vector<Hop>> activeRoutes;
    std::ofstream routes, departures;

    int target(int id) const;
    void receive(int block, long cycle);
    void runReady(int owner);

public:
    FftWorkload(std::istream &description, ReadyPackets &queues);
    int gatewayId() const { return gateway; }
    int count() const { return transforms * packetsPerFFT; }
    int destination(int id) const;
    void recordHop(int id, int router, long cycle, bool leaving);
    void retire(int id, long injected, long cycle);
};

#endif
