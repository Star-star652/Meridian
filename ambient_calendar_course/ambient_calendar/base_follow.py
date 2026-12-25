"""One opt-in face session. Publish coarse intent to a foreground local receiver only."""
import asyncio
import os
import secrets
import socket
import struct
import time

from . import deepseek

# Linux abstract socket. No address on disk or TCP listener. The receiver
# verifies the sender UID and binds to one random session before accepting input.
ADDRESS = b"\0meridian-base-v1-" + str(getattr(os, "getuid", lambda: -1)()).encode()
PACKET = struct.Struct("!16sQb")  # random session, capture monotonic ns, sector
HOLD, CLOSED = 2, 3
MAX_AGE_MS = 300
REACQUIRE_S = .30
SIDE_EDGE = .45
# Keep hysteresis inside the centre band, including the narrow 10% setting.
RETURN_MARGIN = min(.055, (.5 - SIDE_EDGE) / 2)


def publish(packet) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as out:
            out.setblocking(False)
            return out.sendto(packet, ADDRESS) == len(packet)
    except OSError:
        # No local operator, or receiver busy. Never buffer a retry.
        return False


class BaseFollow:
    def __init__(self, owner, limiter=None, available=lambda: True):
        self.owner = owner
        self.key = secrets.token_bytes(16)
        self.opened_ns = time.monotonic_ns()
        self.state = "busy"
        self.available = available
        self.source = None
        self.policy = {}
        self.last_ms = self.ready_ms = 0
        self.ever_seen = self.tracking = False
        self.sector = None
        self.sector_command = self.command = HOLD
        self.ready_after = 0
        # Session-local diagnostics. Delivery means a successful datagram
        # write only, never that the receiver or the motor acted on it.
        self.received = self.accepted = self.delivered = 0
        self.age_ms = None
        self.reason = "waiting"
        self.limiter = limiter
        self.next_check = 0
        self.attempted = None
        self.policy_ms = None
        self.task = None
        self.lease = None
        self.touch(pulse=True)

    def snapshot(self):
        return dict(received=self.received, accepted=self.accepted, delivered=self.delivered,
                    age_ms=self.age_ms, reason=self.reason)

    def receipt(self):
        # A local datagram connect only checks for a bound listener. There is
        # no packet, lease refresh, position, or request to the model here.
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as probe:
                probe.setblocking(False)
                probe.connect(ADDRESS)
            listening = True
        except OSError:
            listening = False
        return dict(base_state=self.state, base_source=self.source,
                    policy_ms=self.policy_ms, receiver_online=listening)

    def note_frame(self, captured_ms, reason, wall=None):
        self.received += 1
        if wall is None:
            wall = time.time_ns() // 1_000_000
        self.age_ms = wall - captured_ms if captured_ms is not None else None
        self.reason = "off" if self.state == "off" else reason

    def touch(self, *, pulse=False):
        if self.lease:
            self.lease.cancel()
        if self.state != "off":
            self.lease = asyncio.get_running_loop().call_later(20, self.hold, True)
        if not pulse or self.state not in {"busy","waiting","unavailable"}:
            return
        # A second camera waits without reserving the receiver or saving
        # coordinates. Only a new pulse after the other session exits can claim.
        if self.state != "waiting" and not self.available():
            self.state = "busy"
            return
        if time.monotonic() < self.next_check:
            return
        self.next_check = time.monotonic() + 1
        bridge = deepseek.session_start()
        if bridge is None:
            self.state = "waiting"
        elif bridge == self.attempted:
            # Never repeat a billed request on each video frame after a failure.
            self.state = "unavailable"
        else:
            self.state = "planning"
            self.policy_ms = None
            self.task = asyncio.create_task(self.prepare())

    async def prepare(self):
        try:
            if self.limiter:
                await self.limiter()
            self.attempted = deepseek.session_start()
            if self.attempted is None:
                self.state = "waiting"
                return
            started = time.monotonic()
            policy = await asyncio.to_thread(deepseek.request_motion_policy)
            self.policy_ms = round((time.monotonic() - started) * 1000)
            if (isinstance(policy, dict) and set(policy) == {"acquire", "follow", "reacquire"}
                    and all(v in ("orient", "hold") for v in policy.values())):
                self.policy = policy
                self.source = "deepseek"
                self.ready_ms = time.time_ns() // 1_000_000
                self.state = "ready"
                return
        except Exception:
            pass  # Calendar input and speech work independently.
        self.state = "unavailable" if deepseek.session_start() is not None else "waiting"

    def hold(self, close=False):
        if self.state == "off":
            return
        if self.state == "busy":
            if close:
                self.lease.cancel()
                self.state = self.reason = "off"
            return
        if self.tracking:
            self.tracking = False
            self.ready_after = time.monotonic() + REACQUIRE_S
            self.sector = None
            self.sector_command = self.command = HOLD
        if close:
            if self.task:
                self.task.cancel()
            self.lease.cancel()
            self.state = "off"
        self.reason = "off" if close else "waiting"
        publish(PACKET.pack(self.key, time.monotonic_ns(), CLOSED if close else HOLD))

    def seen(self, x, captured_ms):
        if self.state != "ready" or time.monotonic() < self.ready_after:
            self.note_frame(captured_ms, "cooldown" if self.state == "ready" else "waiting")
            return
        wall = time.time_ns() // 1_000_000
        self.note_frame(captured_ms, "waiting", wall)
        if (not captured_ms or captured_ms <= max(self.last_ms, self.ready_ms)
                or not -100 <= wall - captured_ms <= MAX_AGE_MS):
            self.hold()
            self.reason = "stale"
            return
        self.accepted += 1
        self.last_ms = captured_ms
        # Choose at acquisition or a real change of sector only. A held
        # acquisition cannot turn into a follow just because another frame came.
        side = -1 if x < SIDE_EDGE else 1 if x > 1 - SIDE_EDGE else 0
        # Crossing back inside a guide immediately cancels outward steps.
        # Pause at the boundary until the face is clearly back in the centre.
        pause = side == 0 and ((self.sector == -1 and x < SIDE_EDGE + RETURN_MARGIN)
                               or (self.sector == 1 and x > 1 - SIDE_EDGE - RETURN_MARGIN))
        if not pause and side != self.sector:
            event = "follow" if self.tracking else "reacquire" if self.ever_seen else "acquire"
            self.sector_command = side if self.policy[event] == "orient" else HOLD
            self.sector = side
        self.command = HOLD if pause else self.sector_command
        self.ever_seen = self.tracking = True
        captured = time.monotonic_ns() - max(0, wall - captured_ms) * 1_000_000
        sent = publish(PACKET.pack(self.key, captured, self.command))
        if pause:
            self.reason = "cooldown"
        elif self.command == HOLD:
            self.reason = "policy_hold"
        elif sent:
            self.delivered += 1
            self.reason = "sent"
        else:
            self.reason = "no_receiver"
