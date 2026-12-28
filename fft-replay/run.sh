#!/bin/bash
set -eu
cd "$(dirname "$0")"
root="${OMNETPP_ROOT:-/home/alikhm/w/projects/omnetpp-6.1}"
export PATH="$root/bin:$PATH"
export LD_LIBRARY_PATH="$root/lib:$PWD/qt/usr/lib/x86_64-linux-gnu:${LD_LIBRARY_PATH:-}"
export OMNETPP_IMAGE_PATH="$root/images"
if [[ ! -e replay.so || Replay.cc -nt replay.so ]]; then
    g++ -std=c++17 -O2 -shared -fPIC -I"$root/include" Replay.cc -L"$root/lib" -loppsim -o replay.so
fi
exec opp_run -l ./replay.so -n . -u "${UI:-Qtenv}" omnetpp.ini "$@"
