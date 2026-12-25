"""Read-only Orin recorder for a single per-run folder. No SDK or motion commands."""
from pathlib import Path
import os
import socket
import struct
import threading
import time

import httpx
from dotenv import dotenv_values


def observe_link(folder, done):
    # Keep all network reads out of the motor and CAN sampling loops.
    token = dotenv_values(Path.home() / "meridian-web-node/ambient_calendar_course/.env")["APP_TOKEN"]
    with httpx.Client(base_url="http://127.0.0.1:8002/api/", trust_env=False,
                      timeout=1, headers={"Authorization": "Bearer " + token}) as client, (
            folder / "link.log").open("x", buffering=1) as log:
        seen = {}
        while not done.is_set():
            try:
                rows = client.get("web-nodes").raise_for_status().json()["devices"]
                for row in rows:
                    health = row.get("follow_health")
                    if not row["online"] or not health or not row["camera"]:
                        continue
                    key = row["device_id"]
                    if seen.get(key) == row["last_seen_at"]:
                        continue
                    seen[key] = row["last_seen_at"]
                    print(time.monotonic_ns(), row["last_seen_at"], row["presence"],
                          *(health.get(k) for k in ("synced", "rtt_ms", "scan_ms", "detected", "submitted")),
                          file=log)
            except (httpx.HTTPError, ValueError, KeyError):
                print(time.monotonic_ns(), "status_unavailable", file=log)
            done.wait(.6)


def record(folder):
    # The foreground launcher starts this process in a fresh directory.
    # Only advertise readiness once CAN is open and the first log exists.
    done = threading.Event()
    try:
        with socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW) as bus, (
                folder / "j1.log").open("x", buffering=1) as log:
            keys = (0x2A5, 0x251, 0x155)
            mask = socket.CAN_EFF_FLAG | socket.CAN_RTR_FLAG | socket.CAN_SFF_MASK
            bus.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FILTER,
                           b"".join(struct.pack("=II", k, mask) for k in keys))
            bus.settimeout(.1)
            bus.bind(("can1",))
            threading.Thread(target=observe_link, args=(folder, done), daemon=True).start()
            print(time.monotonic_ns(), "begin", time.time_ns(), file=log)
            (folder / "recording").touch(exist_ok=False)
            deadline = time.monotonic() + 360
            last = {}
            check = 0
            while time.monotonic() < deadline:
                now = time.monotonic()
                if now >= check:
                    check = now + .2
                    if (folder / "events.log").exists() or (folder / "finished").exists():
                        deadline = min(deadline, now + 3)
                try:
                    key, size, raw = struct.unpack("=IB3x8s", bus.recv(16))
                except socket.timeout:
                    continue
                if key not in keys or size != 8:
                    continue
                val = (struct.unpack(">hhi", raw)[::2] if key == 0x251
                       else (struct.unpack_from(">i", raw)[0],))
                stamp = time.monotonic_ns()
                prev, when = last.get(key, (None, 0))
                if val != prev or stamp - when >= 250_000_000:
                    print(stamp, {0x2A5: "j1", 0x251: "drive", 0x155: "target"}[key], *val, file=log)
                    last[key] = val, stamp
            print(time.monotonic_ns(), "end", file=log)
    finally:
        done.set()
        (folder / "recording").unlink(missing_ok=True)


if __name__ == "__main__":
    os.umask(0o077)
    record(Path(__file__).resolve().parent)
