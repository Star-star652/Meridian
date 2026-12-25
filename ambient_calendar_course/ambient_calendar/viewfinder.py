"""One-way, opt-in phone preview. No capture history or actuator methods."""
import asyncio
import base64
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import time
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import Field

from .base_follow import ADDRESS, HOLD, MAX_AGE_MS
from .companion import Target
from .schemas import StrictModel
from .service import Problem

FRAME_TTL = 1.25
VIEWER_TTL = 15
SHARE_TTL = 5
JPEG = "data:image/jpeg;base64,"

# Receive-only display channel. Only the existing foreground receiver can
# send from ADDRESS. The web node never opens the robot bus.
DISPLAY = b"\0meridian-j1-display-v1-" + str(getattr(os, "getuid", lambda: -1)()).encode()
REPORT = struct.Struct("!QBi")
STATES = ("preview", "waiting", "ready", "settling", "sent", "moving", "arrived", "offline")


class Receiver:
    def __init__(self):
        self.sock = self.timer = self.last = None

    def close(self):
        if self.timer:
            self.timer.cancel()
        if self.sock:
            self.sock.close()
        self.sock = self.timer = self.last = None

    def snapshot(self, *, since_ns=None):
        unknown = dict(state="unknown", j1_mdeg=None)
        if not hasattr(socket, "SO_PASSCRED"):
            return unknown
        try:
            if self.sock is None:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                self.sock.setblocking(False)
                self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
                self.sock.bind(DISPLAY)
            if self.timer:
                self.timer.cancel()
            self.timer = asyncio.get_running_loop().call_later(5, self.close)
            for _ in range(32):
                try:
                    data, ancillary, flags, sender = self.sock.recvmsg(REPORT.size, socket.CMSG_SPACE(12))
                except BlockingIOError:
                    break
                if flags or sender != ADDRESS or len(data) != REPORT.size:
                    continue
                if not any(level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS
                           and len(raw) >= 12 and struct.unpack("3i", raw[:12])[1] == os.getuid()
                           for level, kind, raw in ancillary):
                    continue
                stamp, state, angle = REPORT.unpack(data)
                if state < len(STATES) and 0 <= time.monotonic_ns() - stamp < 2_000_000_000:
                    self.last = stamp, STATES[state], angle
            if since_ns is not None:
                # A phone wants only recent feedback from this run. Never fall
                # back to another session or infer movement from a bound socket.
                if (not self.last or self.last[0] < since_ns or
                        time.monotonic_ns() - self.last[0] > 450_000_000):
                    return unknown
            if self.last and time.monotonic_ns() - self.last[0] < 1_800_000_000:
                _, state, angle = self.last
                return dict(state=state, j1_mdeg=None if state in {"preview","waiting","offline"} else angle)
            # A silent bound socket might still be at START. It is not evidence of motion.
            names = Path("/proc/net/unix").read_bytes().splitlines()
            if not any(line.endswith(b" @" + ADDRESS[1:]) for line in names):
                return dict(state="offline", j1_mdeg=None)
        except OSError:
            self.close()
        return unknown


class Start(StrictModel):
    code: str = Field(pattern=r"^[0-9]{4}$")
    device_id: UUID
    run_id: UUID | None = None


class Grant(StrictModel):
    share: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class Frame(Grant):
    image: str = Field(max_length=64032)
    presence: Literal["present", "absent", "multiple", "lost", "acquiring"]
    target: Target | None = None
    captured_ms: int = Field(ge=0, le=500, strict=True)


def same_origin(request):
    origin = request.headers.get("origin")
    if origin and (urlsplit(origin).scheme, urlsplit(origin).netloc) != (request.url.scheme, request.url.netloc):
        raise Problem("不接受跨站调用", 403)


def private(**result):
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


class Finder:
    def __init__(self):
        self.receiver = Receiver()
        self.ticket = self.viewer = self.code = self.share = None
        self.device = self.run = self.frame = self.expiry = None
        self.captured = self.resume_until = 0
        self.changed = asyncio.Event()
        self.seq = self.ticket_until = self.live_until = self.share_until = 0

    def update(self, frame=None, captured=0):
        if self.expiry:
            self.expiry.cancel()
            self.expiry = None
        self.seq += 1
        self.frame, self.captured = frame, captured
        if frame:
            self.expiry = asyncio.get_running_loop().call_later(
                max(0, FRAME_TTL - (time.monotonic() - captured)), self.update)
        self.changed.set()
        self.changed = asyncio.Event()

    def unshare(self):
        self.share = self.device = self.run = None
        self.update()

    def close(self):
        self.receiver.close()
        self.viewer = self.code = None
        self.unshare()

    def renew(self):
        now = time.monotonic()
        if not self.code:
            self.code = f"{secrets.randbelow(10000):04}"
        self.live_until = now + VIEWER_TTL
        self.resume_until = now + 3600

    def expire(self):
        now = time.monotonic()
        if self.viewer and now >= self.resume_until:
            self.close()
        elif self.code and now >= self.live_until:
            # A hidden Mac may come back, but the phone must opt in again.
            self.code = None
            self.unshare()
        elif self.share and now >= self.share_until:
            self.unshare()

    def check_viewer(self, request):
        same_origin(request)
        self.expire()
        auth = request.headers.get("authorization", "")
        if not self.viewer or not hmac.compare_digest(auth.encode(), ("Bearer " + self.viewer).encode()):
            raise Problem("请重新打开取景窗", 401)

    def check_phone(self, grant):
        self.expire()
        if not self.share or not hmac.compare_digest(grant.share, self.share):
            raise Problem("取景已结束", 409)

    def intent(self, node, visible):
        run = node.companion.runs.get(self.device)
        if not run or run.run_id != self.run:
            return "off"
        if not run.base:
            return "unavailable" if run.follow_requested else "off"
        base = run.base
        if base.state == "busy":
            return "unavailable"
        if base.state != "ready":
            return base.state
        if not visible or not base.tracking or time.time_ns() // 1_000_000 - base.last_ms > MAX_AGE_MS:
            return "idle"
        return {-1: "left", 1: "right", 0: "center", HOLD: "hold"}.get(base.command, "idle")


def install_viewfinder(app, node, session_cookie):
    finder = Finder()

    @app.post("/api/viewfinder/launch")
    async def launch():
        # The app bearer is required here. A phone cookie is scoped to /api/web-node/.
        if not node.config.app_token or not node.companion.base_enabled:
            raise Problem("当前节点未提供取景", 404)
        finder.ticket = secrets.token_urlsafe(32)
        finder.ticket_until = time.monotonic() + 45
        return {"ticket": finder.ticket}

    @app.post("/viewfinder/claim")
    async def claim(request: Request):
        same_origin(request)
        # No bearer has been issued yet. Bound the unauthenticated body before parsing.
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 256:
                raise Problem("请求过大", 413)
            raw.extend(chunk)
        try:
            ticket = json.loads(raw)["ticket"]
        except (ValueError, KeyError, TypeError):
            ticket = None
        if not (finder.ticket and isinstance(ticket, str) and ticket.isascii()
                and time.monotonic() < finder.ticket_until and hmac.compare_digest(ticket, finder.ticket)):
            raise Problem("请重新打开取景窗", 401)
        finder.ticket = None
        previous = finder.code
        finder.close()
        finder.viewer = secrets.token_urlsafe(32)
        finder.renew()
        while not finder.code or finder.code == previous:
            finder.code = f"{secrets.randbelow(10000):04}"
        return private(token=finder.viewer, code=finder.code)

    @app.get("/viewfinder/live")
    async def live(request: Request, after: int = 0):
        finder.check_viewer(request)
        finder.renew()
        if after == finder.seq:
            try:
                await asyncio.wait_for(finder.changed.wait(), timeout=1.5)
            except asyncio.TimeoutError:
                pass
            finder.check_viewer(request)
        frame = None
        age = time.monotonic() - finder.captured
        if after != finder.seq and finder.frame and age < FRAME_TTL:
            frame = dict(finder.frame, age_ms=int(1000 * age))
        return private(code=finder.code, seq=finder.seq, frame=frame, receiver=finder.receiver.snapshot())

    @app.delete("/viewfinder/live")
    async def stop(request: Request):
        finder.check_viewer(request)
        finder.close()
        return private(ok=True)

    @app.get("/api/web-node/finder/available")
    async def available():
        finder.expire()
        return {"code": finder.code, "sharing": bool(finder.share), "receiving": bool(finder.frame)}

    @app.post("/api/web-node/finder/start")
    async def start(payload: Start, request: Request):
        finder.expire()
        if not finder.viewer or payload.code != finder.code or finder.share:
            raise Problem("取景配对已变更或已占用", 409)
        cookie = request.cookies.get(session_cookie)
        if cookie:
            row = node.service.db.one("SELECT device_id FROM web_sessions WHERE digest=?",
                                      (node.session_digest(cookie),))
            if not row or row["device_id"] != str(payload.device_id):
                raise Problem("请使用已配对的设备", 403)
        finder.device, finder.run = payload.device_id, payload.run_id
        finder.share = secrets.token_urlsafe(32)
        finder.share_until = time.monotonic() + SHARE_TTL
        return {"share": finder.share}

    @app.post("/api/web-node/finder/frame")
    async def frame(payload: Frame):
        finder.check_phone(payload)
        try:
            data = base64.b64decode(payload.image.removeprefix(JPEG), validate=True)
        except ValueError:
            data = b""
        if not payload.image.startswith(JPEG) or not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
            raise Problem("需要 JPEG 画面", 422)
        now = time.monotonic()
        finder.share_until = now + SHARE_TTL
        target = payload.target if payload.presence == "present" else None
        finder.update(dict(image=payload.image, presence=payload.presence,
                           target=target.model_dump() if target else None, base=finder.intent(node, target is not None)),
                      now - payload.captured_ms / 1000)
        return {"ok": True}

    @app.post("/api/web-node/finder/stop")
    async def unshare(payload: Grant):
        finder.check_phone(payload)
        finder.unshare()
        return {"ok": True}

    return finder.receiver
