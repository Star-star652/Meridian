"""One deliberate terminal cue, one checked J1 step. No camera or model inputs."""
from collections import deque
import fcntl
import os
from pathlib import Path
import select
import subprocess
import sys
import termios
import time
import tty

HERE = Path(__file__).resolve().parent
# Clockwise, a small correction, back to the reference, and a slightly different return.
OFFSETS = (-11000, -20000, -13000, 0, 12000, 19000, 7000, 0)
TICKET_NS = 1_100_000_000
INTERVAL_NS = 200_000_000
UNIT = "meridian-base-receiver.service"


def sequence(start):
    # At the edges, take one or two separately keyed steps into the stage.
    # Keep the whole cycle in the existing sector with room for feedback tolerance.
    if abs(start) > 45000:
        raise RuntimeError("J1 不在演示范围内")
    lead = []
    side = -1 if start < 0 else 1
    center = start
    while abs(center) > 24000:
        center -= side * 12000
        lead.append(center)
    cycle = [center + v for v in OFFSETS]
    if center < 0:
        cycle = cycle[4:] + cycle[:4]
    return lead, cycle


class Cues:
    """Only accept one recent, board-issued readiness ticket. Never queue a key."""
    def __init__(self, clock=time.monotonic_ns):
        self.clock = clock
        self.stopping = False
        self.partial = b""
        self.tickets = deque(maxlen=6)
        self.key = None
        self.plan = None
        self.number = 1
        self.last_issue = None
        self.pending = None
        self.started = clock()

    def stop(self, *_):
        self.stopping = True

    def emit(self, line):
        try:
            data = (line + "\n").encode("ascii")
            if os.write(1, data) != len(data):
                self.stop()
        except OSError:
            self.stop()

    def invalidate(self):
        self.key = self.last_issue = None
        self.tickets.clear()

    def drain(self):
        self.key = None
        if self.clock() - self.started > 900_000_000_000:
            self.stop()
        if not select.select([0], [], [], 0)[0]:
            return
        try:
            data = os.read(0, 2048)
        except OSError:
            self.stop()
            return
        if not data or len(data) + len(self.partial) > 512:
            self.stop()
            return
        lines = (self.partial + data).split(b"\n")
        self.partial = lines.pop()
        if b"q" in lines:
            self.stop()
        elif len(lines) == 1 and not self.partial and lines[0].isdigit() and len(lines[0]) <= 20:
            self.key = int(lines[0])

    def fresh(self):
        return (not self.stopping and self.key in self.tickets
                and 0 <= self.clock() - self.key < TICKET_NS)

    def take(self, anchor, pose):
        if self.stopping or self.pending is not None:
            return None
        if self.plan is None:
            self.plan = sequence(anchor[0])
        lead, cycle = self.plan
        index = self.number - 1
        goal = lead[index] if index < len(lead) else cycle[(index-len(lead)) % len(cycle)]
        if self.fresh():
            return (goal, *anchor[1:])
        now = self.clock()
        if self.last_issue is None or now - self.last_issue >= INTERVAL_NS:
            self.last_issue = now
            self.tickets.append(now)
            self.emit(f"@R {now} {self.number} {pose[0]} {goal}")
        return None

    def sent(self, target):
        self.invalidate()
        self.pending = target
        self.emit(f"@S {self.number} {target}")

    def arrived(self, position):
        if self.pending is None or abs(position-self.pending) > 280:
            raise RuntimeError("本步没有确认到位")
        self.emit(f"@A {self.number} {position}")
        self.number += 1
        self.pending = None
        self.invalidate()


def simulate(cues):
    """No SDK import, controller socket, service operation or CAN interface."""
    pose = (0, 20000, -20000, 0, 0, 0)
    ready = time.monotonic()
    while not cues.stopping:
        cues.drain()
        now = time.monotonic()
        if now >= ready and not cues.stopping:
            goal = cues.take(pose, pose)
            if goal and cues.fresh():
                cues.sent(goal[0])
                time.sleep(.45)
                pose = goal
                cues.arrived(pose[0])
                ready = time.monotonic() + .2
        time.sleep(.01)


def operate(cues):
    if sys.platform != "linux" or HERE != Path("/home/nvidia/meridian/manual-demo") or os.getuid() != 1000:
        raise RuntimeError("只能在指定的 Orin 项目目录运行")
    sys.path.insert(0, str(HERE))
    sys.path.insert(1, str(HERE.parent / "scripts"))
    import piper_base_follow as follow
    import piper_base_demo as demo
    if Path(demo.__file__).resolve() != HERE.parent / "scripts/piper_base_demo.py":
        raise RuntimeError("控制脚本路径不正确")
    lockdir = Path("/run/user/1000/meridian-follow")
    lockdir.mkdir(mode=0o700, exist_ok=True)
    lock = os.open(lockdir, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def status(field):
            return subprocess.check_output(["systemctl","--user","show",UNIT,"-p",field,"--value"],
                                           text=True, timeout=4).strip()
        if status("ActiveState") == "active":
            if status("StatusText") not in ("等待手机会话和稳定方向", "等待手机会话和居中位置"):
                raise RuntimeError("正常跟随仍在使用，请先在手机停止会话并等待底座静止")
            subprocess.run(["systemctl","--user","stop",UNIT],check=True,timeout=12)
        if status("ActiveState") not in ("inactive","failed"):
            raise RuntimeError("常开接收仍未退出")
        if Path("/sys/class/net/can1/operstate").read_text().strip() not in ("up","unknown"):
            raise RuntimeError("can1 未就绪")
        # Resume only. The common controller holds the same exclusive lock and
        # validates all feedback. No enable, reset, gripper command or auto-home.
        follow.run(None, follow.Intent(), None, resume=True, manual=cues)
    finally:
        os.close(lock)


class Keyboard:
    def __init__(self):
        self.ticket = self.shown = self.pressed = None
        self.last_key = -10.
        self.waiting_until = 0.

    def notice(self, line, now):
        parts = line.split()
        if not parts:
            return
        if parts[0] == "@R":
            token, number, start, end = map(int, parts[1:])
            if number == self.pressed and now < self.waiting_until:
                return
            self.ticket = token, number, now
            if self.shown != number:
                direction = "左 · 顺时针" if end < start else "右 · 逆时针"
                print(f"  {number:02}  {direction} {abs(end-start)/1000:.1f}°  →  J1 {end/1000:+g}°    [空格]", flush=True)
                self.shown = number
        elif parts[0] in ("@S","@A"):
            self.ticket = None
            self.shown = None
            if parts[0] == "@A":
                print(f"      已到 {int(parts[2])/1000:+.2f}°", flush=True)
        else:
            print(line, flush=True)

    def press(self, data, now):
        if not data or any(k in data for k in (b"q",b"Q",b"\x1b",b"\x03")):
            return b"q\n"
        quiet = now - self.last_key >= .5
        self.last_key = now
        if data != b" " or not quiet or not self.ticket:
            return None
        token, number, received = self.ticket
        self.ticket = None
        self.shown = None
        if now - received > .65:
            print("等链路恢复再按，本次未发送。", flush=True)
            return None
        self.pressed = number
        self.waiting_until = now + 1.6
        return f"{token}\n".encode()


def console(command, preview=False):
    if not sys.stdin.isatty():
        raise RuntimeError("需要在现场终端操作")
    print("无电机预演" if preview else "手动演示 · 仅 J1，夹爪空载全开，路径清空，人在范围外且急停可达。", flush=True)
    print("看到方向后按空格走一步，运动中按键丢弃。Q 在本步结束后退出，最长 15 分钟。", flush=True)
    keys = Keyboard()
    saved = termios.tcgetattr(0)
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
    buf = b""
    try:
        tty.setcbreak(0)
        while True:
            ready = select.select([0,child.stdout],[],[],.2)[0]
            # Process input before new readiness messages. A key already in
            # the TTY while moving cannot turn into an action after arrival.
            if 0 in ready:
                out = keys.press(os.read(0,1024), time.monotonic())
                if out:
                    child.stdin.write(out)
                    if out == b"q\n":
                        break
            if child.stdout in ready:
                chunk = os.read(child.stdout.fileno(),4096)
                if not chunk:
                    break
                lines = (buf + chunk).split(b"\n")
                buf = lines.pop()
                for line in lines:
                    keys.notice(line.decode(errors="replace"),time.monotonic())
    except (KeyboardInterrupt,BrokenPipeError):
        pass
    finally:
        termios.tcsetattr(0,termios.TCSADRAIN,saved)
        child.stdin.close()
        try:
            rc = child.wait(timeout=9)
        except subprocess.TimeoutExpired:
            child.terminate()
            rc = child.wait(timeout=5)
        child.stdout.close()
    if rc:
        raise RuntimeError("演示连接已结束，未自动重试。请核对现场状态。")
    print("预演结束。" if preview else "手动演示已结束，未重启自动跟随，未失能。")


def main(mode):
    if mode in ("--worker","--virtual"):
        if sys.stdin.isatty():
            raise RuntimeError("请使用终端入口")
        # A slow console must never block the board's feedback loop.
        os.set_blocking(1, False)
        if mode == "--virtual":
            simulate(Cues())
        else:
            operate(Cues())
        return
    if mode not in ("--demo","--preview"):
        raise RuntimeError("使用 --demo 或 --preview")
    preview = mode == "--preview"
    if preview or sys.platform == "linux":
        command = [sys.executable, "-B", "-u", str(Path(__file__).resolve()), "--virtual" if preview else "--worker"]
    else:
        command = ["/usr/bin/ssh","-T","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes",
                   "-o","ClearAllForwardings=yes","-o","ConnectTimeout=12","-o","ServerAliveInterval=3",
                   "-o","ServerAliveCountMax=2","meridian-edge",
                   'exec "$HOME/meridian/.conda-env/bin/python" -B -u "$HOME/meridian/manual-demo/piper_manual_demo.py" --worker']
    console(command, preview)


if __name__ == "__main__":
    try:
        main(sys.argv[1] if len(sys.argv)==2 else "")
    except (RuntimeError, OSError, subprocess.SubprocessError, StopIteration) as exc:
        sys.exit(f"演示结束。{exc}")
