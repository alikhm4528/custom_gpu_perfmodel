simple Replay
{
    parameters:
        int cyclesPerFrame = default(1);
        int packetId = default(-1);
        double cyclesPerSecond = default(35);
}

network FftReplay
{
    parameters:
        @display("bgb=960,660,#101c30");
    submodules:
        player: Replay {
            @display("p=929,28;i=block/control,is=vs");
        }
}
