"""Passive PiPER feedback comparison on Orin. Never opens the motion SDK."""

import argparse
from bisect import bisect_left
import math
from pathlib import Path
import socket
import statistics
import struct
import time


def collect(seconds):
    keys = (0x2A1, 0x2A5, 0x2A6, 0x2A7, *range(0x251, 0x257))
    frames = {k: [] for k in keys}
    tx = Path("/sys/class/net/can1/statistics/tx_packets")
    before = int(tx.read_text())
    with socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW) as rx:
        mask = socket.CAN_EFF_FLAG | socket.CAN_RTR_FLAG | socket.CAN_SFF_MASK
        filters = b"".join(struct.pack("=II", k, mask) for k in keys)
        rx.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FILTER, filters)
        rx.setsockopt(socket.SOL_SOCKET, 35, 1)  # SO_TIMESTAMPNS, Linux arm64
        rx.bind(("can1",))
        rx.settimeout(.05)
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                frame, metadata, _, _ = rx.recvmsg(16, 128)
            except socket.timeout:
                continue
            key, length, data = struct.unpack("=IB3x8s", frame)
            if length != 8 or key not in frames:
                continue
            sec, ns = next(struct.unpack("@ll", b) for level, opt, b in metadata
                           if level == socket.SOL_SOCKET and opt == 35)
            frames[key].append((sec * 10**9 + ns, data))
    print("CAN TX change", int(tx.read_text()) - before)
    if not all(frames.values()):
        raise RuntimeError("Incomplete feedback")
    return frames


def paired(frames, axis):
    # Joint data arrive every 5 ms and motor data every 10 ms. Use a single
    # nearest neighbour for each motor sample, including the correct joint half.
    data = frames[0x2A5 + axis // 2]
    stamps = [t for t, _ in data]
    if any(a >= b for a, b in zip(stamps, stamps[1:])):
        raise RuntimeError("Unordered timestamps")
    for t, raw in frames[0x251 + axis]:
        k = bisect_left(stamps, t)
        j = min(range(max(k - 1, 0), min(k + 1, len(data))), key=lambda i: abs(stamps[i] - t))
        skew = abs(t - stamps[j])
        if skew > 2_500_000:
            continue
        joint = struct.unpack(">ii", data[j][1])[axis % 2] / 1000
        speed, _, motor = struct.unpack(">hhi", raw)
        yield t, joint, math.degrees(motor * .001), speed, skew


def report(frames):
    print("Controller status", frames[0x2A1][0][1].hex(), "->", frames[0x2A1][-1][1].hex())
    print("Degrees, matched pairs only. Each motor count spans ~0.0573 degrees.")
    for axis in range(6):
        values = list(paired(frames, axis))
        if len(values) < 10:
            raise RuntimeError(f"J{axis+1} insufficient matched samples")
        _, q, m, speed, skew = zip(*values)
        residual = [a-b for a,b in zip(q,m)]
        print(f"J{axis+1} pairs={len(q)}/{len(frames[0x251+axis])} "
              f"max_skew_ms={max(skew)/1e6:.3f} "
              f"joint={q[0]:+.3f}->{q[-1]:+.3f} motor={m[0]:+.3f}->{m[-1]:+.3f} "
              f"median_diff={statistics.median(residual):+.3f} "
              f"median_flipped_diff={statistics.median(abs(a+b) for a,b in zip(q,m)):.3f} "
              f"peak_speed_mrad_s={max(map(abs,speed))}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, choices=range(1, 61), default=2)
    report(collect(parser.parse_args().seconds))
