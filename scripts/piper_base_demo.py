"""Shared PiPER CAN feedback reader. No standalone motor command in this module."""

import socket
import struct
import time
from pathlib import Path

BUS = "can1"
STATUS = 0x2A1
PAIRS = (0x2A5, 0x2A6, 0x2A7)
DRIVES = tuple(range(0x261, 0x267))
COMMANDS = (0x151, 0x155, 0x156, 0x157)
MOTORS = tuple(range(0x251, 0x257))
TX = Path("/sys/class/net") / BUS / "statistics/tx_packets"
now = time.monotonic


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def delta(p, q):
    return max(abs(a - b) for a, b in zip(p, q))


def samples(bus, echoes=None, motors=None):
    """Only yield complete, recent raw poses. SDK command limits stay enabled."""
    seen, raw, group = {}, {}, set()
    deadline = now() + 0.6
    while True:
        require(now() < deadline, "feedback timeout")
        try:
            frame, anc, _, _ = bus.recvmsg(16, 128)
        except socket.timeout:
            continue
        key, length, data = struct.unpack("=IB3x8s", frame)
        require(length == 8, "bad CAN frame")
        stamp = next((struct.unpack("@ll", b) for level, typ, b in anc
                      if level == socket.SOL_SOCKET and typ == 35), None)
        require(stamp is not None, "missing receive timestamp")
        t = stamp[0] + stamp[1] * 1e-9
        require(-0.01 <= time.time() - t < 0.08, "stale CAN frame")
        if key in COMMANDS:
            if echoes is not None:
                echoes.append((t, key, data))
            continue
        if key in MOTORS:
            if motors is not None:
                motors.append((t, key, *struct.unpack(">hhi", data)))
            continue
        raw[key], seen[key] = data, t
        if key == STATUS:
            require(data[1] != 1, "controller reports emergency stop")
            require(data[0] in (0, 1) and data[1] == data[3] == 0
                    and data[6:] == bytes(2), f"arm status {data.hex()}")
        if key in DRIVES:
            require(data[5] in (0, 64), f"drive {key:#x} fault {data.hex()}")
            continue
        group.add(key)
        if len(group) < 4 or len(raw) < 10:
            continue
        group.clear()
        if max(seen[i] for i in (STATUS, *PAIRS)) - min(seen[i] for i in (STATUS, *PAIRS)) > 0.020:
            continue
        require(time.time() - min(seen[i] for i in DRIVES) < 0.165, "stale drive status")
        pose = tuple(v for i in PAIRS for v in struct.unpack(">ii", raw[i]))
        deadline = now() + 0.080
        yield pose, raw[STATUS], tuple(raw[i][5] for i in DRIVES)


def interrupted(sig, _frame):
    raise InterruptedError(f"signal {sig}")
