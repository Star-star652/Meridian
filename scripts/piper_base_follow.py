"""Supervised Orin follow session. Default preview never opens CAN or the PiPER SDK."""
import argparse
from collections import deque
from contextlib import contextmanager
import fcntl
import math
import os
from pathlib import Path
import select
import signal
import socket
import struct
import subprocess
import sys
import time

# Same local wire format as ambient_calendar/base_follow.py. Only a sector,
# timestamp and random session tag cross this boundary. No actuator values.
ADDRESS = b"\0meridian-base-v1-" + str(os.getuid()).encode()
PACKET = struct.Struct("!16sQb")
DISPLAY = b"\0meridian-j1-display-v1-" + str(os.getuid()).encode()
DISPLAY_PACKET = struct.Struct("!QBi")
PREVIEW, WAITING, READY, SETTLING, SENT, MOVING, ARRIVED, EXIT = range(8)
HOLD, CLOSED = 2, 3
AGE_NS = 300_000_000  # Absolute age at dispatch, not the gap between samples.
MIN_PAIR_NS = 100_000_000
PAIR_NS = 550_000_000
LIMIT = 45_000  # Absolute J1 endpoints in millidegrees. Centre is J1 zero.
STEP = 15_000  # One closed-loop step per new pair, never a queued trajectory.
STEP_PAUSE_S = .20  # Manual cues retain the original pause after arrival.
FOLLOW_SPEED_PERCENT = 8
LIFT = (20_000, -20_000)  # Absolute J2/J3 targets, in millidegrees.
LIFT_BASE_S = 4.35  # Original short-move timeout, including dwell.
LIFT_MAX_S = 10.0
LIFT_BUDGET_MDEG_S = 2500  # For timing only, never a speed sent to the arm.
PREVIOUS_LIFTS = ((2_000, -2_000), (4_000, -4_000), (10_000, -10_000), (15_000, -15_000))
TICK = math.degrees(.001) * 1000
SETTLE_S = .36
RECEIVER_UNIT = "meridian-base-receiver.service"
SESSION_IDLE_NS = 20_000_000_000
IDLE_DWELL_S = .6
IDLE_J5_MDEG = 1_000  # Absolute window about the original resident handoff only.
J5_DWELL_MDEG = 150  # Local idle variation about a fixed sample, never a target.
# Observed on this fixture with the empty 100 mm gripper physically open
# and its motor off. Feedback only, never a limit for powered movement.
PASSIVE_100MM_MAX_UM = 101_100
_trace = None


def trace(event, *values):
    # Bounded RAM only in the control loop. No file/SSH writes or session IDs.
    if _trace is not None:
        _trace.append((time.monotonic_ns(), event, *values))


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def listen():
    source = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    source.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
    source.bind(ADDRESS)
    source.setblocking(False)
    return source


class Display:
    """One-way best-effort readout. Never wait for or read a viewer response."""
    def __init__(self, source):
        self.source = source
        self.last = self.state = None

    def update(self, state, j1=0):
        now = time.monotonic_ns()
        if state == self.state and now - self.last < 250_000_000:
            return
        self.last, self.state = now, state
        if not hasattr(self.source, "sendto"):
            return
        try:
            self.source.sendto(DISPLAY_PACKET.pack(now, state, j1), DISPLAY)
        except OSError:
            pass  # The viewer is optional and the source socket is nonblocking.


def packet(source):
    data, anc, flags, _ = source.recvmsg(PACKET.size, socket.CMSG_SPACE(12))
    require(not flags and len(data) == PACKET.size, "invalid intent packet")
    require(any(struct.unpack("3i", raw)[1] == os.getuid() for level, kind, raw in anc
                if level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS),
            "foreign sender")
    return PACKET.unpack(data)


class Intent:
    """Consume only fresh samples. No queue, replay or transfer between phones."""
    def __init__(self):
        self.key = None
        self.previous = self.last = 0
        self.side = None
        self.after = time.monotonic_ns()
        self.closed = False

    def discard(self):
        self.side = None
        self.after = time.monotonic_ns()

    def wait_fresh(self, source, seconds):
        # A packet already in transit may predate the operator's confirmation.
        # Discard it and wait for a genuinely newer sample within the same deadline.
        self.discard()
        end = time.monotonic() + seconds
        while not self.closed:
            remaining = end - time.monotonic()
            if remaining <= 0 or not select.select([source], [], [], remaining)[0]:
                return False
            self.latest(source)
            # A keepalive/HOLD proves that a session exists, not that a
            # usable direction has reached this receiver. Zero is centre.
            if (not self.closed and self.key and self.last > self.after
                    and self.side in (-1, 0, 1)):
                return True
        return False

    def wait_direction(self, source, seconds):
        """Wait for two fresh matching samples in any sector of one camera session."""
        self.discard()
        end = time.monotonic() + seconds
        trace("waiting_direction")
        while not self.closed:
            left = end - time.monotonic()
            if left <= 0:
                break
            ready = select.select([source, sys.stdin], [], [], left)[0]
            if sys.stdin in ready:  # Enter or terminal EOF cancels before SDK access.
                trace("cancelled")
                return False
            if source not in ready:
                break
            side = self.latest(source)
            if side is not None:
                trace("direction_confirmed", self.last, side)
                return True
        if self.closed:
            raise RuntimeError("网页跟随会话已关闭或更换，本轮结束。")
        raise RuntimeError("未收到连续两帧同向位置。请检查网页跟随状态后重新运行。")

    def latest(self, source):
        sample = None
        for _ in range(32):
            try:
                key, stamp, side = packet(source)
                trace("input", stamp, side)
            except BlockingIOError:
                break
            if self.key is not None and key != self.key:
                self.closed = True
                return None
            if side == CLOSED:
                self.closed = True
                return None
            if not 0 <= time.monotonic_ns() - stamp <= AGE_NS:
                sample = self.side = None
                continue
            if stamp <= max(self.last, self.after):
                continue
            if sample is not None and side != sample:
                # A reversal inside a batch must break the previous pair even
                # when only the final sample is retained.
                self.side = None
            self.key = key
            self.last = stamp
            sample = side
            if side == HOLD:
                self.side = None
        else:
            self.discard()
            return None
        if sample not in (-1, 0, 1) or self.closed:
            return None
        gap = self.last - self.previous
        if sample == self.side and gap < MIN_PAIR_NS:
            # Preserve the first observation across sub-100 ms clock jitter.
            # No timed dispatch: a new observation must complete the pair.
            return None
        stable = sample == self.side and gap <= PAIR_NS
        self.previous, self.side = self.last, sample
        return sample if stable else None


def held_pose(pose):
    # A previous session can still be holding the original zero pose.
    original = 0 <= pose[1] <= 420 and -420 <= pose[2] <= 0
    raised = any(max(abs(actual - goal) for actual, goal in zip(pose[1:3], target)) <= 420
                 for target in (*PREVIOUS_LIFTS, LIFT))
    return (abs(pose[0]) <= LIMIT + 300 and (original or raised)
            and abs(pose[3]) <= 90000 and abs(pose[4]) <= 60000 and abs(pose[5]) <= 90000)


class BaseStillness:
    """Separate controller arrival from permission to dispatch another step."""
    def __init__(self):
        self.samples = deque()
        self.hold = deque()
        self.joint = None

    def observe(self, stamp, speed, ticks, joint):
        if self.joint != joint or (self.samples and not 0 < stamp - self.samples[-1][0] < .08):
            self.samples.clear()
            self.hold.clear()
        self.joint = joint
        self.samples.append((stamp, speed, ticks))
        self.hold.append(self.samples[-1])
        while len(self.hold) > 1 and stamp - self.hold[1][0] >= IDLE_DWELL_S:
            self.hold.popleft()
        while len(self.samples) > 1 and stamp - self.samples[1][0] >= SETTLE_S:
            self.samples.popleft()

    def joint_steady(self):
        return bool(self.samples and self.samples[-1][0] - self.samples[0][0] >= SETTLE_S)

    def at_position(self):
        # The joint position must remain unchanged for the entire dwell.
        # The coarser drive encoder can alternate between adjacent ticks.
        if not self.joint_steady():
            return False
        ticks = [s[2] for s in self.samples]
        return max(ticks) - min(ticks) <= 1

    def quiet(self):
        if not self.at_position():
            return False
        # For a new command also require a steady final encoder sample and
        # bound the cumulative absolute speed. Never cancel opposing pulses.
        end, _, final = self.samples[-1]
        if any(ticks != final and end-stamp < .08 for stamp, _, ticks in self.samples):
            return False
        travel = active = 0.0
        prev = self.samples[0][0]
        for stamp, speed, _ in self.samples:
            dt = stamp - prev
            if speed:
                travel += abs(speed) * dt
                active += dt
            prev = stamp
        return travel < 1.0 and active < .08

    def confirmed_hold(self):
        """Resident receiver only. Verify a long fixed joint despite velocity pulses."""
        if not self.hold:
            return False
        end, speed, _ = self.hold[-1]
        start, _, first = self.hold[0]
        if speed or end - start < IDLE_DWELL_S:
            return False
        # observe() resets this entire window for any change in joint angle.
        # Require a contiguous 100 Hz stream within one drive tick, with a
        # real stationary plateau. Persistent tick oscillation is not a hold.
        low = high = last_tick = first
        previous = since = start
        plateau = recent = run = 0.0
        positive = negative = False
        for stamp, v, tick in self.hold:
            dt = stamp - previous
            previous = stamp
            low, high = min(low, tick), max(high, tick)
            if dt > .025 or high-low > 1 or abs(v)*dt >= .5:
                return False
            if tick != last_tick:
                since, last_tick = stamp, tick
            plateau = max(plateau, stamp-since)
            # Bound each uninterrupted one-way excursion independently.
            # The final 80 ms must also stay below one tick in absolute travel.
            if v:
                positive |= v > 0
                negative |= v < 0
                run = (run if run*v > 0 else 0.0) + v*dt
                if abs(run) >= 1.0:
                    return False
            if end - stamp < .08:
                recent += abs(v)*dt
        return plateau >= .08 and recent < 1.0 and positive and negative


def same_wrist(reference, pose, ticks):
    # Compare to the beginning of the dwell, never the preceding sample.
    angles, encoders = reference
    return (pose[3] == angles[0] and pose[5] == angles[2]
            and abs(pose[4] - angles[1]) <= J5_DWELL_MDEG
            and all(abs(ticks[j] - encoders[j-3]) <= 1 for j in (3, 4, 5)))


class HeldJoints:
    """Distinguish a short speed pulse from movement of the five held axes."""
    def __init__(self):
        self.position = None
        self.last = self.since = 0.0
        self.pulses = deque()

    def observe(self, now, pose, ticks, speeds):
        position = pose[1:3], ticks[1:3], ticks[3], ticks[5]
        dt = now - self.last
        self.last = now
        if (position != self.position or not 0 < dt < .025
                or not same_wrist(self.wrist, pose, ticks)):
            self.since = now
            self.position = position
            self.wrist = pose[3:], ticks[3:]
            self.pulses.clear()
            return False
        while self.pulses and now - self.pulses[0][0] >= .08:
            self.pulses.popleft()
        peak = max(map(abs, speeds[1:]))
        if peak:
            self.pulses.append((now, peak * dt))
        # Never restart from a sustained or high-energy disturbance.
        if sum(travel for _, travel in self.pulses) >= 1.0:
            self.since = now
        return now - self.since >= IDLE_DWELL_S


def target_for(anchor, current, side, polarity):
    require(side in (-1, 0, 1) and polarity in (-1, 1), "invalid direction")
    require(abs(current[0]) <= LIMIT + 300, "outside session sector")
    endpoint = side * polarity * LIMIT
    # A direction change across zero must be confirmed again near the centre.
    if current[0] * endpoint < 0 and abs(current[0]) > 300:
        endpoint = 0
    remaining = endpoint - current[0]
    if abs(remaining) <= 300:
        return None
    goal = current[0] + max(-STEP, min(STEP, remaining))
    require(abs(goal) <= LIMIT and abs(goal-current[0]) <= STEP, "invalid base target")
    return (goal, *anchor[1:])


def except_j5(values):
    return (*values[:4], values[5])


def with_j5(values, wrist):
    return (*values[:4], wrist, values[5])


def preview(source, intent):
    print("Preview only. Waiting for two fresh matching samples.", flush=True)
    display = Display(source)
    last = None
    while not intent.closed:
        display.update(PREVIEW)
        if not select.select([source], [], [], 20)[0]:
            return
        side = intent.latest(source)
        if side is not None and side != last:
            print("Camera", ("left", "centre", "right")[side+1], flush=True)
            last = side
        if intent.side is None:
            last = None


def start_receiver(expected, pose, opening):
    """Only called after the foreground SDK, lock and input socket are closed."""
    directory = Path.cwd()
    cmd = ["systemd-run", "--user", "--quiet", "--collect", "--unit=" + RECEIVER_UNIT,
           "--service-type=notify", "--property=Restart=no", "--property=UMask=0077",
           "--property=TimeoutStartSec=12s", "--property=TimeoutStopSec=8s",
           "--property=StandardOutput=null", "--property=StandardError=journal",
           "--working-directory=" + str(directory),
           "--setenv=PYTHONPATH=" + str(Path.home() / "meridian/scripts"),
           sys.executable, "-B", "-u", str(Path(__file__).resolve()), "--trace", "receiver.log",
           "--receiver", str(expected), str(opening), *map(str, pose)]
    # Type=notify makes systemd-run wait for READY without tying the unit to SSH.
    result = subprocess.run(cmd, stdin=subprocess.DEVNULL)
    require(result.returncode == 0, "保持已确认，常开启动未获确认。请用 --status 查看，勿重复使能。")
    print("Orin 底座接收已就绪，可以关闭终端。手机点「开始使用」后可直接从侧面入镜。", flush=True)


class Receiver:
    """Volatile handoff, no entry into the standby/enable/gripper code path."""
    def __init__(self, handoff):
        self.expected, self.opening, *pose = handoff
        self.pose = tuple(pose)
        self.stopping = False
        self.active = False
        self.paused = False
        self.ready = False
        self.align = None

    def stop(self, *_):
        self.stopping = True

    def notify(self, message):
        address = os.environ["NOTIFY_SOCKET"]
        if address.startswith("@"):
            address = "\0" + address[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(message.encode(), address)

    def report(self):
        if self.paused:
            text = "已收到方向，等待原姿态稳定" if self.active else "等待原姿态稳定，暂停跟随"
        else:
            text = "已收到稳定方向，跟随中" if self.active else "等待手机会话和稳定方向"
        self.notify(("" if self.ready else "READY=1\n") + "STATUS=" + text)
        self.ready = True

    def set_active(self, value):
        if self.ready and self.active == value:
            return
        self.active = value
        self.report()
        trace("receiver_active" if value else "receiver_waiting")

    def read_camera(self, intent, source):
        """Any stable sector can start a session. Never carry a pair across sessions."""
        if not self.ready or (intent.key is not None and
                              time.monotonic_ns() - intent.last > SESSION_IDLE_NS):
            intent = Intent()
            self.set_active(False)
        side = intent.latest(source)
        if intent.closed:
            # Observe close and camera changes even during a mechanical pause.
            self.set_active(False)
            return Intent(), None
        if not self.active and side is not None:
            trace("direction_confirmed", intent.last, side)
            self.set_active(True)
            # The first lateral pair can pass directly to the normal motion
            # checks. A centered start must never move an offset base home.
            if side == 0:
                intent.discard()
                return intent, None
        return intent, side

    def align_camera(self, intent, side, now, stopped, can_wait):
        # Called AFTER draining all new phone packets, including HOLD/CLOSE.
        # Match a live observation to a zero-speed report within four drive
        # cycles. Keep only its timestamp; never retain a target or extend age.
        if self.align is not None:
            stamp, deadline = self.align
            if (not can_wait or stamp != intent.last or intent.side is None or now > deadline
                    or not 0 <= time.monotonic_ns() - stamp <= AGE_NS):
                self.align = None
            elif stopped:
                side, self.align = intent.side, None
        if side is not None and not stopped and can_wait:
            self.align = intent.last, now + .04
            return None
        return side

    def check_hold(self, arm, bus, demo):
        require(self.opening in (70_000, 100_000) and len(self.pose) == 6
                and held_pose(self.pose) and demo.delta(self.pose[1:3], LIFT) <= 420,
                "无有效的初始化交接姿态")
        end = time.monotonic() + .6
        first_stamp = None
        for pose, status, flags in demo.samples(bus):
            require(not self.stopping and int(demo.TX.read_text()) == self.expected,
                    "交接取消或有其他控制端")
            require(status[:5] == bytes((1, 0, 1, 0, 0)) and flags == (64,)*6
                    and demo.delta(self.pose, pose) <= 80, "初始化后保持状态发生变化")
            if time.monotonic() >= end - .35:
                stamp, width = check_passive_gripper(arm, self.opening)
                if first_stamp is None:
                    first_stamp = stamp
            if time.monotonic() >= end:
                require(tuple(arm.GetArmEnableStatus()) == (True,)*6, "SDK enable mismatch")
                require(stamp - first_stamp >= .25, "交接时未取得连续夹爪反馈")
                trace("passive_disabled", width)
                return
        raise RuntimeError("交接时反馈中断")


def follow(arm, bus, demo, expected, source, intent, polarity, *, opening, center_start=False,
           prepared_pose=None, receiver=None, manual=None):
    require(manual is None or (source is None and receiver is None and prepared_pose is not None),
            "manual mode requires a separate, verified hold")
    display = Display(source)
    reported = READY
    motors = deque(maxlen=128)
    stream = demo.samples(bus, motors=motors)
    motor = {}
    base = BaseStillness()
    held = HeldJoints()
    anchor = drives = goal = None
    started = time.monotonic()
    until = started + .6
    moving = configured = False
    quiet_since = None
    quiet_wrist = None
    next_pause_log = 0.0
    wrist_drive = None
    settled = None
    motion_seen = False
    arrived_until = 0
    try:
        while True:
            pose, status, flags = next(stream)
            check_passive_gripper(arm, opening, require_open=manual is not None)
            current = time.monotonic()
            if manual is not None:
                manual.drain()
                if manual.stopping and not moving:
                    return
            for t, can_id, speed, _, raw in motors:
                motor[can_id] = t, speed, raw
                if can_id == demo.MOTORS[0]:
                    base.observe(t, speed, raw, pose[0])
            motors.clear()
            require(status[:4] == b"\x01\x00\x01\x00" and flags == (64,)*6,
                    "requires enabled, fault-free MOVE J hold; no reset or enable requested")
            tx = int(demo.TX.read_text())
            require(tx <= expected, "another controller is sending")
            if anchor is None:
                require(status[4] == 0 and tx == expected, "not at rest")
                require(held_pose(pose), "requires the held demo pose")
                require(prepared_pose is None or demo.delta(prepared_pose, pose) <= 80,
                        "等待网页期间姿态已改变，本轮退出")
                anchor = goal = pose
                trace("start", pose[0])
                if manual is None:
                    print("Current J1 (mdeg)", pose[0], "held. Waiting for a stable face.", flush=True)
            # The handoff remains immutable. A resting wrist can settle to a
            # slightly different reading before the first camera session.
            resident = receiver is not None and receiver.ready
            if resident:
                require(abs(pose[4] - anchor[4]) <= IDLE_J5_MDEG and abs(pose[4]) <= 60_000,
                        "J5 outside original hold window")
            if resident and not moving:
                require(demo.delta(except_j5(pose)[1:], except_j5(anchor)[1:]) <= 420, "hold changed")
            else:
                require(demo.delta(pose[1:], goal[1:]) <= 420, "hold changed")
            require(abs(pose[0]) <= LIMIT + 300, "outside session sector")
            if len(motor) < 6:
                require(current < until, "missing drive feedback")
                continue
            stamps, speeds, raw = zip(*(motor[k] for k in demo.MOTORS))
            fixed = resident and held.observe(current, pose, raw, speeds)
            wall = time.time()
            require(max(stamps) <= wall and wall - min(stamps) < .08, "stale drive feedback")
            require(abs(raw[0]*TICK-pose[0]) < 300, "base feedback mismatch")
            if drives is None:
                drives = raw
                wrist_drive = raw[4]
            if resident:
                require(abs(raw[4]-drives[4]) <= math.ceil(IDLE_J5_MDEG/TICK),
                        "J5 drive outside original hold window")
            if resident and not moving:
                require(demo.delta(except_j5(raw)[1:], except_j5(drives)[1:])*TICK <= 420,
                        "held drive moved")
            else:
                require(demo.delta(raw[1:], with_j5(drives, wrist_drive)[1:])*TICK <= 420,
                        "held drive moved")
            if moving:
                if not motion_seen and pose[0] != departure and raw[0] != departure_drive:
                    motion_seen = True
                    trace("moving", pose[0])
                display.update(MOVING if motion_seen else SENT, pose[0])
                arrived = (tx == expected and status[4] == 0 and not any(speeds[1:])
                           and min(stamps) > sent and demo.delta(pose, goal) <= 280
                           and abs(raw[0]*TICK-goal[0]) + TICK <= 280)
                if manual is None:
                    # Drain while moving. Only observations from the final
                    # uninterrupted arrival dwell can seed a new pair.
                    if not arrived or settled is None:
                        intent.discard()
                    if receiver is not None:
                        intent, _ = receiver.read_camera(intent, source)
                        if not receiver.active:
                            center_start = True
                    elif not intent.closed:
                        intent.latest(source)
                settled = (settled or current) if arrived else None
                if (settled is None or current - settled < SETTLE_S
                        or speeds[0] != 0 or not base.at_position()):
                    if current >= deadline:
                        trace("timeout", goal[0], *pose, *raw, *speeds, status[4], expected-tx)
                        raise RuntimeError(f"base arrival timeout: J1 {pose[0]}/{goal[0]} mdeg, "
                                           f"speed {speeds[0]} mrad/s, motion status {status[4]}, "
                                           f"in band {arrived}, stable position {base.at_position()}")
                    continue
                moving = False
                reported = ARRIVED
                arrived_until = current + .5
                trace("settled", pose[0])
                display.update(ARRIVED, pose[0])
                if manual is not None:
                    manual.arrived(pose[0])
                    if manual.stopping:
                        return
                else:
                    print("Holding J1 (mdeg)", pose[0], flush=True)
                # Never dispatch from the dwell itself. Require a new capture
                # made after verified arrival, still subject to base.quiet().
                until = current + (STEP_PAUSE_S if manual is not None else 0)
                if manual is None:
                    if receiver is None and intent.closed:
                        return
                    continue
            # Keep the strict handoff check. While resident, re-check the
            # entire wrist against its original hold before accepting drift.
            tolerance = 280 if configured else 80
            error = demo.delta(pose[:3], goal[:3]) if resident else demo.delta(pose, goal)
            stationary = status[4] == 0 and error <= tolerance
            wrist_shift = resident and (demo.delta(pose[3:], goal[3:]) > tolerance or
                                        abs(raw[4]-wrist_drive)*TICK > 420)
            if receiver is not None:
                if receiver.stopping:
                    return  # Finish monitoring an in-flight step before exiting.
                if not receiver.ready:
                    require(stationary, "not stationary")
                    require(tx == expected, "CAN transmission mismatch")
                intent, side = receiver.read_camera(intent, source)
                side = receiver.align_camera(
                    intent, side, current, not any(speeds),
                    stationary and not wrist_shift and not receiver.paused
                    and current >= until and base.at_position() and (fixed or not any(speeds[1:])))
                if not receiver.active:
                    center_start = True
            if not stationary or wrist_shift or (receiver is not None and receiver.paused):
                require(receiver is not None and receiver.ready and status[4] in (0, 1)
                        and error <= 420, "not stationary")
                require(tx == expected, "CAN transmission mismatch")
                if not receiver.paused:
                    trace("idle_pause", status[4], *(p-g for p, g in zip(pose, goal)))
                    receiver.paused = True
                    receiver.report()
                    center_start = True
                # Keep only the session key. Neither half of a turn may be
                # carried from the pause into the next stationary window.
                intent.discard()
                display.update(SETTLING, pose[0])
                drift_error = max(abs((raw[j]-drives[j])*TICK - (pose[j]-anchor[j]))
                                  for j in (3, 4, 5))
                if current >= next_pause_log:
                    trace("pause_check", status[4], error, pose[4], raw[4], int(fixed),
                          int(base.at_position()), round(drift_error), *speeds)
                    next_pause_log = current + .5
                if (not stationary or (any(speeds[1:]) and not fixed) or not base.at_position()
                        or max(abs(pose[j]-anchor[j]) for j in (3, 5)) > 280
                        or drift_error > 280):
                    quiet_since = None
                    continue
                if quiet_since is None or not same_wrist(quiet_wrist, pose, raw):
                    quiet_since = current
                    quiet_wrist = pose[3:], raw[3:]
                if (current - quiet_since < IDLE_DWELL_S or any(speeds)
                        or not (base.quiet() or base.confirmed_hold())):
                    continue
                if wrist_shift:
                    # JointCtrl takes all six angles. Hold the verified current
                    # wrist on the next base step instead of correcting it back.
                    # anchor and drives still bound total drift across steps.
                    goal = (*goal[:3], *pose[3:])
                    wrist_drive = raw[4]
                    trace("wrist_stable", anchor[4], pose[4], raw[4])
                receiver.paused, quiet_since = False, None
                receiver.report()
                trace("idle_ready", *pose)
                continue
            if any(speeds[1:]) and fixed:
                # A pulse at a verified hold still vetoes this
                # sample. It need not erase the preceding 600 ms of hold data.
                display.update(SETTLING, pose[0])
                continue
            if any(speeds[1:]) or (speeds[0] and not base.joint_steady()):
                # While idle, wait for a fresh stationary window. Do not act on
                # earlier detections or issue a stop for a transient velocity.
                if resident and receiver.active and current >= next_pause_log:
                    trace("speed_wait", pose[0], pose[4], raw[4], *speeds)
                    next_pause_log = current + .5
                intent.discard()
                display.update(SETTLING, pose[0])
                until = current + .6
                if manual is not None:
                    manual.invalidate()
                elif receiver is None:
                    require(current - started < 180 and current - intent.last/1e9 < 20,
                            "no stationary window")
                continue
            if current < until:
                # A fresh pair can form while the zero-speed timer runs.
                # No action is allowed here. Another fresh sample must arrive
                # after the window.
                if manual is not None:
                    manual.invalidate()
                elif receiver is None:
                    intent.latest(source)
                    if intent.closed:
                        return
                display.update(SETTLING if reported != ARRIVED else ARRIVED, pose[0])
                continue
            require(tx == expected, "CAN transmission mismatch")
            if manual is not None:
                side = None
            elif receiver is None:
                if select.select([sys.stdin], [], [], 0)[0] or current - started >= 180:
                    return
                side = intent.latest(source)
                if intent.closed or time.monotonic_ns() - intent.last > SESSION_IDLE_NS:
                    return
            elif not receiver.active:
                display.update(WAITING, pose[0])
                continue
            if reported == ARRIVED and current >= arrived_until:
                reported = READY
            if (speeds[0] != 0 or base.joint != pose[0]
                    or not (base.quiet() or (resident and base.confirmed_hold()))):
                # Keep sampling during drive quantization noise. No target is
                # buffered: a new live frame must itself pass the dispatch gate.
                if resident and side is not None:
                    trace("base_wait", pose[0], speeds[0], raw[0], int(base.at_position()))
                display.update(SETTLING, pose[0])
                if base.joint != pose[0] or not base.joint_steady():
                    intent.discard()
                if manual is not None:
                    manual.invalidate()
                continue
            display.update(reported, pose[0])
            if manual is None and (side is None or intent.last < int(until * 1e9)):
                continue
            if not configured:
                enabled = arm.GetArmEnableStatus()
                require(len(enabled) == 6 and all(enabled), "SDK enable mismatch")
                if (receiver is not None and receiver.stopping) or (manual is not None and manual.stopping):
                    return
                arm.ModeCtrl(0x01, 0x01, FOLLOW_SPEED_PERCENT, 0x00)
                expected += 1
                configured = True
                until = current + .4
                intent.discard()
                if receiver is None and manual is None:
                    print("Enabled hold. Only J1 follows. Enter to end.", flush=True)
                continue
            # A previous round can end off-centre. Merely opening the page
            # on a centred face must not command a return to zero.
            if center_start and side == 0:
                continue
            if manual is not None:
                target = manual.take(anchor, pose)
                if target is None:
                    continue
                require(target[1:] == anchor[1:] and abs(target[0]) <= LIMIT
                        and 0 < abs(target[0]-pose[0]) <= STEP, "invalid manual step")
            else:
                target = target_for(goal, pose, side, polarity)
            if target is None:
                # A confirmed outward intent at an endpoint already counts.
                center_start = False
                continue
            require(int(demo.TX.read_text()) == expected, "lost exclusive control")
            if manual is None:
                age = time.monotonic_ns() - intent.last
                if not 0 <= age <= AGE_NS:
                    intent.discard()
                    continue
            elif not manual.fresh():
                manual.invalidate()
                continue
            goal = target
            departure, departure_drive = pose[0], raw[0]
            if (receiver is not None and receiver.stopping) or (manual is not None and manual.stopping):
                return
            motion_seen = False
            moving = True
            arm.JointCtrl(*target)
            center_start = False
            sent = time.time()
            if manual is None:
                trace("sent", target[0], departure, intent.last, age)
            else:
                manual.sent(target[0])
            display.update(SENT, pose[0])
            expected += 3
            deadline, settled = current + 4, None
            if manual is None:
                print(f"J1 target {target[0]} mdeg, capture age {age // 1_000_000} ms", flush=True)
    except BaseException:
        if moving:
            trace("stop_requested")
            arm.EmergencyStop(0x01)
            print("Stop requested, unconfirmed. No automatic reset.", file=sys.stderr)
        raise


def gripper_feedback(arm, limit, *, passive=False):
    """Unclamped V2 feedback in micrometres. No zeroing or error clearing."""
    message = arm.GetArmGripperMsgs()
    stamp = message.time_stamp
    width = message.gripper_state.grippers_angle
    status = message.gripper_state.status_code
    require(-.01 <= time.time() - stamp < .08, "夹爪反馈已过期")
    require(not (status & 0x3f), "夹爪驱动故障")
    # Closed feedback on this unit can be slightly negative (-2.3 mm).
    # Never derive a new zero or increase the opening target from that offset.
    enabled = bool(status & 0x40)
    upper = (PASSIVE_100MM_MAX_UM if passive and not enabled and limit == 100_000
             else limit + 1_000)
    require(-3_000 <= width <= upper, f"夹爪反馈超出配置行程 ({width/1000:g} mm)")
    return stamp, width, enabled


def check_passive_gripper(arm, opening, *, require_open=False):
    """Normal tracking requires disabled feedback. Only the manual demo requires full travel."""
    stamp, width, enabled = gripper_feedback(arm, opening, passive=True)
    require(not enabled, "夹爪仍使能，停止跟随。请单独运行 --init-only")
    if require_open:
        require(width >= opening - 1_000,
                f"夹爪未保持全开（{width/1000:g} mm），停止跟随，不自动调整")
    return stamp, width


def prepare_hold(arm, bus, demo, expected, *, init_only=False, allow_standby=False, resume=False,
                 manual_demo=False):
    """One foreground launch only. No reset, retry, or base test turn.

    Enable, mode change, joint target and settling logic taken from the operator's
    Orin piper_base_demo.py (SHA-256 c2bd65c314cd11e8123bdafeafbe93ab53ccfbb309b774b03c3f1294f1c13e9c).
    The demo starts within 2 degrees of centre for a subsequent test turn.
    Here J1 stays at its current heading in the approved follow sector.
    """
    require(not resume or not (init_only or allow_standby), "恢复接收不能同时初始化")
    TX, delta, now = demo.TX, demo.delta, time.monotonic
    stream = demo.samples(bus)
    pose = state = None
    active = False
    stage = "standby"
    opening = None

    def read():
        nonlocal pose, state
        require(not select.select([sys.stdin], [], [], 0)[0], "现场取消了准备")
        pose, state, flags = next(stream)
        require(state[1] == state[3] == 0 and state[6:] == bytes(2),
                "急停或控制器异常，不恢复保持")
        require(len(flags) == 6 and all(x in (0, 64) for x in flags), "驱动状态异常")
        if opening is not None and not init_only:
            check_passive_gripper(arm, opening)
        count = int(TX.read_text())
        require(count <= expected, "another CAN transmitter")
        return state, flags, count

    try:
        state, flags, count = read()
        start = pose
        held = flags == (64,) * 6
        if resume:
            require(held and held_pose(pose) and delta(pose[1:3], LIFT) <= 420,
                    "恢复接收要求六轴已使能并保持在原抬升姿态，未发动作")
        require(held or flags == (0,) * 6, "部分关节已使能，不自动补使能")
        require(held or allow_standby, "六轴未使能。本次未发动作，冷启动请用 --init-only --from-standby")
        require(not (init_only and allow_standby and held), "六轴已使能，请只用 --init-only")
        mode = state[:5]
        if held:
            require(mode == b"\x01\x00\x01\x00\x00", "已使能但不在静止 MOVE J 保持状态")
        else:
            require(mode[0] == mode[4] == 0 and mode[2] in (0, 1), "控制器未处于静止待机")
        trace("hold_check", int(held), *start)
        until = now() + 0.6
        initial_flags = flags
        while True:
            require(state[:5] == mode and flags == initial_flags and count == expected,
                    "准备期间控制状态发生变化")
            require(delta(pose, start) <= 80, "arm not stationary")
            if now() >= until:
                break
            state, flags, count = read()
        require(tuple(arm.GetArmEnableStatus()) == (held,)*6, "SDK enable mismatch")
        if held:
            require(held_pose(pose), "已使能但姿态不在跟随范围，未下发动作")
        else:
            require(abs(pose[0]) <= LIMIT and -3000 <= pose[1] <= 0
                    and 0 <= pose[2] <= 3000 and abs(pose[3]) <= 90000
                    and abs(pose[4]) <= 60000 and abs(pose[5]) <= 90000,
                    "outside follow starting pose")
        start = pose
        # Read the controller's installed travel, never set it. A stale,
        # missing or unsupported reply must fail before any motion.
        stage = "gripper range"
        require(int(TX.read_text()) == expected, "lost exclusive control")
        requested = time.time()
        arm.ArmParamEnquiryAndConfig(param_enquiry=0x04)
        expected += 1
        deadline = now() + .6
        while True:
            state, flags, count = read()
            require(state[:5] == mode and flags == initial_flags and delta(pose, start) <= 80,
                    "查询夹爪时机械臂状态发生变化")
            require(now() < deadline, "未读到夹爪最大行程，未发动作")
            reply = arm.GetGripperTeachingPendantParamFeedback()
            if count == expected and requested <= reply.time_stamp <= time.time() + .01:
                maximum = reply.arm_gripper_teaching_param_feedback.max_range_config
                require(maximum in (70, 100), "夹爪最大行程无效，未发动作")
                break
        opening = maximum * 1000
        trace("gripper_range_mm", maximum)
        if resume:
            _, width = check_passive_gripper(arm, opening, require_open=manual_demo)
            require(held and held_pose(pose) and delta(pose[1:3], LIFT) <= 420,
                    "恢复接收期间姿态改变，未发动作")
            trace("resume_held", width, *pose)
            print(f"保持原姿态，J1 {pose[0]/1000:g}°，失能夹爪 {width/1000:g} mm。", flush=True)
            return expected, pose, opening
        if init_only:
            gripper_feedback(arm, opening)
        else:
            check_passive_gripper(arm, opening)
            if held:
                trace("hold_skipped", *pose)
                print("已在保持，夹爪已失能。跟随仅转底座。", flush=True)
                return expected, pose, opening
        home = (start[0], *LIFT, *start[3:])
        print(f"J2 目标 {home[1]/1000:+g}°、J3 目标 {home[2]/1000:+g}°。底座与腕部保持。", flush=True)
        if not held:
            trace("hold_enable", *start)
            require(int(TX.read_text()) == expected, "lost exclusive control")
            stage, active = "enable", True
            arm.EnableArm(7)
            expected += 1
            deadline, enabled = now() + 1.5, None
            while True:
                state, flags, count = read()
                require(now() < deadline and state[0] == 0, "enable failed")
                require(delta(pose, start) <= 180, "movement during enable")
                if all(flags) and count == expected:
                    if enabled is None:
                        enabled = now()
                    if now() - enabled >= 0.3:
                        break
                else:
                    require(enabled is None, "lost enable")
            require(all(arm.GetArmEnableStatus()), "SDK enable mismatch")

        # The explicit one-shot mode reuses the same absolute targets. Never
        # re-enable held drives or add an offset on successive invocations.
        if not held or delta(pose[1:3], LIFT) > 280:
            # Do not race the first position frame against the switch out of standby.
            # Monitor the full pose throughout the mode transition, without sleeping.
            require(int(TX.read_text()) == expected, "lost exclusive control")
            stage, active = "mode change", True
            epoch = now()
            arm.ModeCtrl(0x01, 0x01, 2, 0x00)
            expected += 1
            confirmed = None
            while True:
                state, flags, count = read()
                elapsed = now() - epoch
                require(all(flags), "lost enable during mode change")
                require(delta(pose, start) <= 180, "movement before first target")
                ready = state[0] == state[2] == 1 and count == expected
                if ready:
                    if confirmed is None:
                        confirmed = elapsed
                    if elapsed - confirmed >= 0.40:
                        break
                else:
                    require(confirmed is None and elapsed < 0.18, "MOVE J not confirmed")
            print(f"MOVE J confirmed at {confirmed*1000:.0f} ms, stable 400 ms", flush=True)

            stage, target = "shoulder/elbow", home
            # The old fixed deadline assumed a short move to zero. The longer
            # of the two parallel moves determines the budget. Reserve 1 s for
            # settling (0.71 s required) and timing variation.
            remaining = [abs(pose[j]-target[j]) for j in (1, 2)]
            budget = min(LIFT_MAX_S, max(LIFT_BASE_S, max(remaining)/LIFT_BUDGET_MDEG_S + 1.0))
            last_progress = [0.0, 0.0]
            next_log = 0.0
            print(stage, "target (mdeg)", target, f"limit {budget:.2f} s", flush=True)
            require(int(TX.read_text()) == expected, "CAN transmission mismatch")
            require(state[0] == state[2] == 1 and all(flags), "not in joint mode")
            trace("hold_target", *target)
            trace("hold_budget_ms", round(budget*1000))
            epoch = now()
            arm.JointCtrl(*target)
            expected += 3
            stable, reverse = None, 0
            while True:
                state, flags, count = read()
                elapsed = now() - epoch
                require(all(flags), "lost enable")
                require(delta(pose[3:], start[3:]) <= 450, "wrist drift")
                require(abs(pose[0] - start[0]) <= 180, "early base movement")
                require(start[1] - 1050 <= pose[1] <= target[1] + 1050 and
                        target[2] - 1050 <= pose[2] <= start[2] + 1050, "shoulder/elbow excursion")
                wrong = pose[1] < start[1] - 1050 or pose[2] > start[2] + 1050
                reverse = reverse + 1 if wrong else 0
                require(reverse < 3, "sustained reverse movement")
                require(state[0] == state[2] == 1, "lost joint mode")
                mode = count == expected
                require(mode or elapsed < 0.18, "CAN count mismatch")
                if elapsed >= next_log:
                    trace("lift_sample", round(elapsed*1000), pose[1], pose[2], state[4])
                    next_log += .25
                # Allow extra time only while both unfinished axes approach
                # their targets. One moving axis cannot mask a stalled one.
                for i, j in enumerate((1, 2)):
                    gap = abs(pose[j]-target[j])
                    if gap <= 280 or gap <= remaining[i] - 100:
                        remaining[i], last_progress[i] = gap, elapsed
                    if elapsed >= LIFT_BASE_S and elapsed-last_progress[i] >= 1.0:
                        trace("lift_stalled", j+1, round(elapsed*1000), gap)
                        raise RuntimeError(f"J{j+1} 抬升无进展，剩余 {gap/1000:.2f}°")
                if elapsed >= budget:
                    trace("lift_timeout", round(elapsed*1000), pose[1], pose[2], state[4])
                    raise RuntimeError(f"arrival timeout after {elapsed:.2f} s, J2 {pose[1]/1000:.2f}°, J3 {pose[2]/1000:.2f}°")
                if mode and state[4] == 0 and delta(pose, target) <= 280:
                    if stable is None or delta(pose, anchor) > 70:
                        stable, anchor = now(), pose
                    if now() - stable >= SETTLE_S + 0.35:
                        trace("lift_settled", round(elapsed*1000), pose[1], pose[2])
                        break
                else:
                    stable = None
        else:
            print("肩肘已到位，保持当前角度。", flush=True)
        require(held_pose(pose), "已停止在目标附近，但肩肘反馈不在跟随范围")
        active = False
        if init_only:
            # Only this explicit, foreground mode can send a 0x159 command.
            # Leave the six arm joints in their verified stationary hold.
            reference = pose
            def read_hold():
                state, flags, count = read()
                require(all(flags) and state[:5] == bytes((1, 0, 1, 0, 0))
                        and delta(pose, reference) <= 180, "夹爪初始化期间关节保持发生变化")
                return count

            stage = "gripper open"
            _, width, enabled = gripper_feedback(arm, opening)
            if width < opening - 1_000:
                require(int(TX.read_text()) == expected, "lost exclusive control")
                trace("gripper_target", opening)
                sent = time.time()
                active = True
                arm.GripperCtrl(opening, 500, 0x01, 0x00)
                expected += 1
                deadline, stable = now() + 4, None
                while True:
                    count = read_hold()
                    stamp, width, enabled = gripper_feedback(arm, opening)
                    require(now() < deadline, f"夹爪未到位，反馈 {width/1000:g} mm，目标 {maximum} mm")
                    if count == expected and stamp > sent and enabled and abs(width - opening) <= 1_000:
                        if stable is None:
                            stable = stamp
                        if stamp - stable >= .25:
                            break
                    else:
                        stable = None

            stage = "gripper disable"
            require(int(TX.read_text()) == expected, "lost exclusive control")
            sent = time.time()
            if enabled:
                # Keep the measured width in the frame, zero effort, disable
                # only the gripper. No close, zero calibration or fault clear.
                trace("gripper_disable", width)
                arm.GripperCtrl(min(width, opening), 0, 0x00, 0x00)
                expected += 1
            deadline, stable = now() + 1.2, None
            while True:
                count = read_hold()
                stamp, width, enabled = gripper_feedback(arm, opening)
                require(now() < deadline, "未确认夹爪失能，未启动跟随")
                if count != expected or stamp <= sent or enabled:
                    require(stable is None, "夹爪失能状态改变，未启动跟随")
                    continue
                active = False
                require(abs(width - opening) <= 1_000, "夹爪失能后开度变化，未重新驱动")
                if stable is None:
                    stable = stamp
                if stamp - stable >= .25:
                    break
            trace("gripper_disabled", width)
        else:
            _, width = check_passive_gripper(arm, opening)
        trace("hold_ready", *pose)
        print(f"肩肘保持已确认，夹爪已失能，开度 {width/1000:g} mm。", flush=True)
        return expected, pose, opening
    except BaseException:
        if active:
            trace("hold_stop_requested")
            arm.EmergencyStop(0x01)
            print("已请求停止，未自动复位。", file=sys.stderr)
        print("准备结束于", stage, "末次位置 (mdeg)", pose, file=sys.stderr)
        raise


@contextmanager
def feedback_bus(demo):
    with socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW) as bus:
        mask = socket.CAN_EFF_FLAG | socket.CAN_RTR_FLAG | socket.CAN_SFF_MASK
        filters = b"".join(struct.pack("=II", i, mask)
                           for i in (demo.STATUS, *demo.PAIRS, *demo.DRIVES, *demo.MOTORS))
        bus.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FILTER, filters)
        bus.setsockopt(socket.SOL_SOCKET, 35, 1)
        bus.settimeout(.015)
        bus.bind((demo.BUS,))
        yield bus


def run(source, intent, polarity, *, center_start=False, prepare=False, init_only=False,
        from_standby=False, receiver=None, resume=False, manual=None):
    # Reuse only the acquisition code of the separate operator-owned demo.
    import piper_base_demo as demo
    with open(demo.__file__, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(manual is None or (resume and source is None and receiver is None),
                "manual mode only accepts an existing hold")
        require(receiver is not None or manual is not None or sys.stdin.isatty(), "foreground terminal required")
        require(not resume or not (receiver or init_only or center_start or prepare or polarity or from_standby),
                "恢复接收不能与其他模式同时使用")
        require(not from_standby or init_only, "仅单次初始化允许指定待机起点")
        require(not prepare or center_start, "hold preparation requires a foreground Mac launch")
        require(not init_only or (not center_start and not prepare and polarity is None),
                "单次初始化不能同时跟随")
        if receiver is not None:
            require(not (init_only or prepare or from_standby or center_start or polarity),
                    "常开接收端不执行初始化")
        elif not center_start and not init_only and not resume:
            print("Waiting for a fresh face direction.", flush=True)
            require(intent.wait_fresh(source, 30), "no fresh face direction; check tracking status")
            if input(f"J1 ±{LIMIT/1000:g} deg, ≤{STEP/1000:g} deg per step, speed {FOLLOW_SPEED_PERCENT}%. Enabled hold, unloaded, full path clear, E-stop ready, sole operator. Type START > ") != "START":
                return
            require(intent.wait_fresh(source, 4), "网页会话已关闭或没有新的位置数据")
        if not init_only and not resume:
            intent.discard()
        sdk = Path("/home/nvidia/.local/lib/python3.10/site-packages")
        sys.path.append(str(sdk))
        import piper_sdk
        require(Path(piper_sdk.__file__).resolve().is_relative_to(sdk / "piper_sdk"), "unexpected SDK")
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, manual.stop if manual is not None else
                          demo.interrupted if receiver is None else receiver.stop)
        expected = int(demo.TX.read_text())
        if receiver is not None:
            require(expected == receiver.expected, "交接前已有其他控制端发令")
        arm = piper_sdk.C_PiperInterface_V2(demo.BUS, start_sdk_joint_limit=True, log_to_file=False)
        require(callable(getattr(arm, "EmergencyStop", None)), "missing stop API")
        arm.ConnectPort(piper_init=False)
        try:
            if receiver is not None:
                with feedback_bus(demo) as bus:
                    receiver.check_hold(arm, bus, demo)
                with feedback_bus(demo) as bus:
                    return follow(arm, bus, demo, expected, source, intent, -1,
                                  opening=receiver.opening, center_start=True,
                                  prepared_pose=receiver.pose, receiver=receiver)
            with feedback_bus(demo) as bus:
                expected, prepared_pose, opening = prepare_hold(
                    arm, bus, demo, expected, init_only=init_only, allow_standby=prepare or from_standby,
                    resume=resume, manual_demo=manual is not None)
            if manual is not None:
                with feedback_bus(demo) as bus:
                    return follow(arm, bus, demo, expected, None, intent, None,
                                  opening=opening, prepared_pose=prepared_pose, manual=manual)
            if resume:
                return expected, prepared_pose, opening
            if init_only:
                print("单次初始化完成。六轴保持使能，夹爪失能。", flush=True)
                return expected, prepared_pose, opening
            if center_start:
                print("请切到网页，必要时点「开始使用」。45 秒内等待稳定方向，可从侧面入镜，回车取消。", flush=True)
                if not intent.wait_direction(source, 45):
                    return
                intent.discard()
            # Reopen the read socket to avoid consuming old frames from the
            # camera wait. Keep the same lock and CAN TX budget throughout.
            with feedback_bus(demo) as bus:
                follow(arm, bus, demo, expected, source, intent, polarity,
                       opening=opening, center_start=center_start, prepared_pose=prepared_pose)
            print("Follow ended. Drives remain enabled.")
        finally:
            arm.DisconnectPort()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--follow", choices=("positive", "negative"),
                        help="supervised session: J1 sign for increasing unmirrored camera x")
    parser.add_argument("--camera-start", "--center-start", dest="center_start", action="store_true",
                        help="operator launches from a foreground terminal, start with any stable face direction")
    parser.add_argument("--prepare-hold", action="store_true",
                        help="allow arm preparation from standby with the empty gripper disabled")
    parser.add_argument("--init-only", action="store_true",
                        help="lift once, open the empty gripper if needed, verify it is disabled, then exit")
    parser.add_argument("--from-standby", action="store_true",
                        help="only with --init-only: require all six drives disabled at launch, then enable")
    parser.add_argument("--wait-after-init", action="store_true",
                        help="hand the verified hold to a temporary Orin user service")
    parser.add_argument("--resume", action="store_true",
                        help="resume receiving from a verified enabled hold without initializing")
    parser.add_argument("--receiver", type=int, nargs=8, help=argparse.SUPPRESS)
    parser.add_argument("--trace", type=Path, help="write numeric timing events on exit to a new private file")
    args = parser.parse_args()
    if args.resume and (args.init_only or args.follow or args.wait_after_init or args.receiver
                        or args.from_standby or args.center_start or args.prepare_hold):
        parser.error("--resume cannot be combined with initialization or follow options")
    if args.receiver is not None or args.wait_after_init or args.resume:
        if (os.getuid() != 1000 or Path.cwd().parent != Path("/run/user/1000/meridian-follow")
                or Path(__file__).resolve().parent != Path.cwd()):
            parser.error("常开交接只能从 Orin 当次运行目录启动")
    if args.receiver is not None and (args.init_only or args.follow or args.wait_after_init
                                      or not os.environ.get("NOTIFY_SOCKET")
                                      or not os.environ.get("INVOCATION_ID")):
        parser.error("常开接收只允许初始化完成后由用户服务接手")
    if args.wait_after_init and not args.init_only:
        parser.error("--wait-after-init requires --init-only")
    if args.from_standby and not args.init_only:
        parser.error("--from-standby requires --init-only")
    if args.init_only and (args.follow or args.center_start or args.prepare_hold):
        parser.error("--init-only cannot be combined with follow options")
    if args.center_start and not args.follow:
        parser.error("--camera-start requires --follow")
    if args.prepare_hold and not args.center_start:
        parser.error("--prepare-hold requires --camera-start and --follow")
    if args.trace:
        _trace = deque(maxlen=8192)
    try:
        with listen() as source:
            try:
                Display(source).update(WAITING if args.follow or args.init_only or args.receiver or args.resume else PREVIEW)
                if args.resume:
                    handoff = run(source, None, None, resume=True)
                elif args.init_only:
                    handoff = run(source, None, None, init_only=True, from_standby=args.from_standby)
                elif args.receiver:
                    run(source, Intent(), None, receiver=Receiver(args.receiver))
                elif args.follow:
                    run(source, Intent(), 1 if args.follow == "positive" else -1,
                        center_start=args.center_start, prepare=args.prepare_hold)
                else:
                    preview(source, Intent())
            finally:
                Display(source).update(EXIT)
        if args.wait_after_init or args.resume:
            start_receiver(*handoff)
    except (Exception, KeyboardInterrupt) as exc:
        trace("aborted")
        sys.exit(f"Ended. {exc}")
    finally:
        if args.trace:
            trace("exit")
            with os.fdopen(os.open(args.trace, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
                for row in _trace:
                    print(*row, file=out)
