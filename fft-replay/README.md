# OMNeT++ FFT Packet Replay

The replay displays packet routes and timestamps captured by BookSim. Build it locally with a C++17-capable `g++` and an installed or built OMNeT++ 6.1. Qtenv playback also requires the Qt runtime used by that OMNeT++ build.

## Generate the replay data

Build BookSim and set up Python as described in the [project README](../README.md). From the repository root, run:

```bash
.venv/bin/python run_fft.py --n 10 --animation
cd fft-replay
```

This writes `fft_packets.csv`, `departures.txt` and `fabric.txt` in this directory. Keep all three files from the same simulation run.

## Build and open Qtenv

From `fft-replay/`, set the path to your own OMNeT++ installation:

```bash
export OMNETPP_ROOT=/path/to/omnetpp-6.1
./run.sh
```

The launcher compiles `Replay.cc` into `replay.so` when the library is missing or the source is newer, then starts Qtenv. The shared library is ignored by Git and should be rebuilt locally after changing the OMNeT++ installation.

To compile by hand from `fft-replay/`, with `OMNETPP_ROOT` set as above, run:

```bash
g++ -std=c++17 -O2 -shared -fPIC \
  -I"$OMNETPP_ROOT/include" Replay.cc \
  -L"$OMNETPP_ROOT/lib" -loppsim -o replay.so
```

Use `./run.sh` to launch the compiled library. To check playback in a terminal, run `UI=Cmdenv ./run.sh`. To sample a long replay every 512 simulated cycles, run `./run.sh '--**.cyclesPerFrame=512'`.
