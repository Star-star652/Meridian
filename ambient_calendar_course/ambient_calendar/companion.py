"""Companion interaction. Virtual poses, optional USB speech and separate J1 intent."""
import asyncio
from collections import deque
from datetime import datetime
import json
import time
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from pydantic import Field

from .schemas import StrictModel, iso, utc_now
from .quick_event import FAST_MODEL, FAST_CONTEXT
from .service import Problem
from .usb_speaker import USBSpeaker
from .base_follow import BaseFollow, REACQUIRE_S


class Target(StrictModel):
    x: float = Field(ge=0, le=1, allow_inf_nan=False)
    y: float = Field(ge=0, le=1, allow_inf_nan=False)
    size: float = Field(ge=0, le=1, allow_inf_nan=False)


class CompanionEvent(StrictModel):
    device_id: UUID
    run_id: UUID
    seq: int = Field(gt=0, strict=True)
    event: Literal["open", "seen", "activate", "report", "card", "pause", "finish",
                   "lost", "multiple", "close", "keepalive", "play"]
    output: Literal["simulation", "orin"] = "simulation"
    card_seq: int | None = Field(default=None, gt=0, strict=True)
    camera: bool = True
    base_follow: bool = Field(default=False, strict=True)
    captured_at_ms: int | None = Field(default=None, gt=0, strict=True)
    acquired: bool = False  # browser already saw a single face in this session
    target: Target | None = None
    day: str = Field(default="today", max_length=24)
    recorded_at: str | None = Field(default=None, max_length=48)
    processor: str = Field(default="local", max_length=48)
    index: int = Field(default=0, ge=0, strict=True)


class Plan(StrictModel):
    """Only bounded, virtual gestures and presentation choices can come from the model."""
    yaw: int = Field(ge=1, le=6, strict=True)
    tilt: int = Field(ge=1, le=3, strict=True)
    nod: int = Field(ge=1, le=3, strict=True)
    speed: int = Field(ge=5, le=15, strict=True)
    gesture: Literal["nod", "tilt"]
    pace: Literal["calm", "normal"]
    glance: Literal["eyes", "head"]


# Checked output from the course Qwen on 2026-12-16. No personal context.
PRESET = Plan(yaw=5, tilt=2, nod=1, speed=6, gesture="nod", pace="normal", glance="eyes")
MODEL = "qwen3.6-27b-agent64k:latest"


async def choose_plan(port, transport=None):
    # No names, video, user speech, agenda or device addresses in this request.
    if not port:
        return PRESET, "preset"
    payload = {
        "model": FAST_MODEL if port == 11436 else MODEL, "stream": False, "think": False, "format": Plan.model_json_schema(),
        "options": {"temperature": 0, "num_predict": 128, **({"num_ctx": FAST_CONTEXT} if port == 11436 else {})},
        "messages": [{"role": "user", "content":
            "为桌面日程助手生成一次模拟会话。底座只左右转，点头和侧倾都只在屏幕上表现。"
            "按给定 JSON 输出 yaw（底座左右幅度），tilt、nod（屏幕角色角度），"
            "speed（百分比），gesture（屏幕汇报姿态），pace（翻页节奏），glance（屏幕注视方式）。"}],
    }
    try:
        async with asyncio.timeout(55), httpx.AsyncClient(transport=transport, timeout=55, trust_env=False) as client:
            response = await client.post(f"http://127.0.0.1:{port}/api/chat", json=payload)
            response.raise_for_status()
            raw = response.json()["message"]["content"]
            return Plan.model_validate(json.loads(raw)), "model-host"
    except (httpx.HTTPError, KeyError, ValueError, TypeError, TimeoutError):
        return PRESET, "fallback"


def spoken_card(agenda, index):
    if not agenda["items"]:
        return "这一天目前没有安排。"
    item = agenda["items"][index]
    stamp = item.get("start_at") or item.get("due_at")
    if stamp:
        local = datetime.fromisoformat(stamp).astimezone(ZoneInfo(agenda["timezone"]))
        prefix = "前一天" if local.date().isoformat() < agenda["date"] else ""
        when = prefix + local.strftime("%H:%M")
    else:
        when = "时间待定"
    suffix = "，截止任务" if item["kind"] == "task" else ""
    if stamp and item["status"] == "needs_clarification":
        suffix += "，时间待明确"
    return f"{when}，{item['title']}{suffix}。"


class SimulatedOutputs:
    """Virtual gestures and silent previews. These calls are never executed."""
    def __init__(self):
        self.history = deque(maxlen=16)
        self.latest = {}
        self.number = 0
        self.speaking = False

    def emit(self, device, action, calls, **data):
        self.number += 1
        command = dict(number=self.number, at=iso(utc_now()), device=device, action=action,
                       simulated=True, executed=False, calls=calls, **data)
        # Never retain a spoken title in the diagnostic log, even during a report.
        summary = command.copy()
        if device == "speaker" and action == "say":
            summary["calls"] = [{"argv": ["speaker-demo", "…"]}]
        self.history.append(summary)
        self.latest[device] = summary
        return command

    def arm(self, action, yaw, plan):
        # Only a J1 offset relative to the session origin. A zero-filled
        # six-axis pose would actively move the other joints to zero.
        calls = [] if action == "hold" else [
            {"method": "base_yaw", "offset_mdeg": yaw, "speed_percent": plan.speed}]
        return self.emit("arm", action, calls, axis="J1", reference="session_start")

    def say(self, text, plan):
        self.speaking = True
        # Estimated dwell in the silent simulator. Never a hardware playback acknowledgement.
        ms = min(30000, max(4800, 1400 + len(text) * (310 if plan.pace == "calm" else 250)))
        return self.emit("speaker", "say", [{"argv": ["speaker-demo", text]}], duration_ms=ms)

    def silence(self):
        if not self.speaking:
            return []
        self.speaking = False
        return [self.emit("speaker", "stop", [{"cancel": "current_utterance"}])]


class Simulation:
    def __init__(self, event, plan, source, speaker=None):
        self.run_id, self.seq = event.run_id, event.seq
        self.last_frame = 0
        self.plan, self.source, self.camera = plan, source, event.camera
        self.outputs = SimulatedOutputs()
        self.speaker = speaker
        self.mode = "orin" if speaker is not None else "simulation"
        self.playable = None
        self.stage = "standby" if self.camera else "wake"
        self.agenda = self.timer = self.motion_timer = None
        self.tracking = False
        self.greeted = False
        self.resume_after = 0.0
        self.yaw_mdeg = 0
        self.generation = 0
        self.touched = time.monotonic()
        self.base = None
        self.follow_requested = event.base_follow

    def snapshot(self):
        return dict(mode=self.mode, stage=self.stage, source=self.source,
                    plan=self.plan.model_dump(), latest=self.outputs.latest,
                    history=list(self.outputs.history),
                    **({"follow": self.base.snapshot()} if self.base else {}))

    def arm(self, action):
        return self.outputs.arm(action, self.yaw_mdeg, self.plan)

    def watch(self):
        if self.timer:
            self.timer.cancel()
        # Connection loss ends the turn. Losing sight only freezes the arm.
        self.timer = asyncio.get_running_loop().call_later(20, self.clear, "expired")

    def hold(self):
        if self.base:
            self.base.hold()
        if self.motion_timer:
            self.motion_timer.cancel()
            self.motion_timer = None
        if not self.tracking:
            return []
        self.tracking = False
        self.resume_after = time.monotonic() + (REACQUIRE_S if self.base else .75)
        return [self.arm("hold")]

    def clear(self, reason):
        if self.base:
            self.base.hold(close=reason in {"close", "expired"})
        if self.timer:
            self.timer.cancel()
            self.timer = None
        self.generation += 1
        self.agenda = None
        if reason == "lost":
            self.greeted = False
        commands = self.silence()
        if self.motion_timer:
            self.motion_timer.cancel()
            self.motion_timer = None
        if reason == "finish":
            self.yaw_mdeg = 0
            self.resume_after = time.monotonic() + 2
            if self.tracking:
                commands.append(self.arm("rest"))
        elif self.tracking:
            commands.append(self.arm("hold"))
        self.tracking = False
        self.stage = reason
        return commands

    def seen(self, target, captured_ms=None):
        if not self.camera or not target:
            raise Problem("缺少稳定的单人目标", 422)
        self.watch()
        # Reacquire only from a new sample after the quiet window. Never
        # schedule delayed motion from a coordinate received during the gap.
        if time.monotonic() < self.resume_after:
            if self.base:
                self.base.note_frame(captured_ms, "cooldown")
            return []
        if self.motion_timer:
            self.motion_timer.cancel()
        self.motion_timer = asyncio.get_running_loop().call_later(1, self.hold)
        if self.base:
            self.base.seen(target.x, captured_ms)
        first = not self.tracking
        self.tracking = True
        if self.stage in {"standby", "expired", "lost", "multiple", "finish"}:
            self.stage = "wake"
        new = round((target.x - .5) * 2 * self.plan.yaw * 1000)
        if not first and abs(new - self.yaw_mdeg) < 400:
            return []
        self.yaw_mdeg = new
        commands = [self.arm("attend" if first else "follow")]
        if not self.greeted:
            self.greeted = True
            commands.extend(self.gesture("nod"))
        return commands

    def silence(self):
        self.playable = None
        if self.speaker:
            self.speaker.cancel(self)
        return self.outputs.silence()

    def card(self, index):
        if not self.agenda or index >= max(1, len(self.agenda["items"])):
            raise Problem("没有对应的日程卡片", 422)
        self.stage = "briefing"
        commands = [*self.silence(), *self.gesture(self.plan.gesture)]
        if self.speaker:
            # Wait for the phone to display this exact card and gate its microphone.
            self.playable = (self.seq, index, time.monotonic() + 8)
            return commands
        speech = spoken_card(self.agenda, index)
        return [*commands, self.outputs.say(speech, self.plan)]

    def gesture(self, kind):
        if self.camera and not self.tracking:
            return []
        return [self.outputs.emit("screen", kind, [])]

    async def process(self, event, load_agenda):
        kind = event.event
        pulse = kind in {"seen", "keepalive"}
        # A newer camera frame must never suppress a slightly delayed stop/close.
        if (event.run_id != self.run_id or self.stage == "close" or event.seq <= self.seq or
                (pulse and event.seq <= self.last_frame)):
            raise Problem("会话已结束或指令已过期", 409)
        if pulse:
            self.last_frame = event.seq
        else:
            self.seq = event.seq
        self.touched = time.monotonic()
        if self.base:
            self.base.touch(pulse=pulse)
        if kind == "finish" and self.stage not in {"listening", "reading", "briefing"}:
            raise Problem("本轮汇报尚未开始", 409)
        if kind in {"lost", "multiple", "close", "finish"}:
            return self.clear(kind)
        if kind == "seen":
            return self.seen(event.target, event.captured_at_ms)
        if kind == "keepalive":
            if self.stage in {"wake", "listening", "reading", "briefing"}:
                self.watch()
            # This pulse contains no location. It cannot acquire a person, start
            # a report or move a held arm. Only a real new frame can do that.
            return self.hold() if self.camera else []
        if kind == "activate":
            # The explicit command may arrive before (or instead of) a
            # best-effort position packet. No coordinates are needed to speak.
            if self.stage not in {"wake", "finish"} and not (
                    self.stage in {"standby", "expired", "multiple", "lost"} and (not self.camera or event.acquired)):
                raise Problem("请等待单人唤醒后重新开始", 409)
            self.stage = "listening"
            self.watch()
            return self.gesture("nod")
        if self.stage not in {"listening", "reading", "briefing"}:
            raise Problem("请先说启动语句或轻触开始汇报", 409)
        if kind == "pause":
            self.generation += 1
            self.stage, self.agenda = "listening", None
            return self.silence()
        if kind == "play":
            if (self.stage != "briefing" or not self.speaker or not self.playable or
                    self.playable[:2] != (event.card_seq, event.index) or
                    time.monotonic() > self.playable[2]):
                raise Problem("这张日程卡已过期或已经播报", 409)
            self.playable = None
            self.watch()
            return await self.speaker.play(self, self.agenda, event.index)
        if kind == "card":
            if self.stage != "briefing":
                raise Problem("本轮汇报已停止", 409)
            return self.card(event.index)
        if kind != "report":
            raise Problem("未知的模拟事件", 422)
        self.generation += 1
        generation = self.generation
        self.stage, self.agenda = "reading", None
        commands = self.silence()
        agenda = await load_agenda(event.day, event.recorded_at, event.processor)
        if generation != self.generation:
            raise Problem("已取消上一次汇报", 409)
        self.agenda = agenda
        return [*commands, *self.card(0)]


class Companion:
    def __init__(self, node):
        self.node = node
        self.speaker = USBSpeaker() if node.settings.get("usb_speaker") and node.config.app_token else None
        self.runs = {}
        self.model_transport = None
        self.planning = None
        self.refresh_at = 0
        self.base_enabled = bool(node.settings.get("base_follow") and node.config.app_token)
        self.next_policy = 0

    async def stop(self):
        if self.planning:
            self.planning.cancel()
            await asyncio.gather(self.planning, return_exceptions=True)
        for run in self.runs.values():
            run.clear("close")
        self.runs.clear()
        if self.speaker:
            await self.speaker.stop()

    def plan(self):
        port = self.node.settings.get("companion_model_port")
        if not port:
            return PRESET, "preset"
        if self.planning is None or time.monotonic() >= self.refresh_at:
            self.refresh_at = time.monotonic() + 300
            self.planning = asyncio.create_task(choose_plan(port, self.model_transport))
        if not self.planning.done():
            return PRESET, "warming"
        return self.planning.result()

    def status(self, device_id):
        run = self.runs.get(device_id)
        if not run:
            raise Problem("尚无模拟记录", 404)
        return run.snapshot()

    async def handle(self, event, owner=None):
        key = event.device_id
        run = self.runs.get(key)
        if run and run.base and run.base.state != "off" and run.base.owner != owner:
            raise Problem("请使用开启跟随的手机", 403)
        if event.base_follow and event.event != "open":
            raise Problem("只能在开始时选择跟随", 422)
        result = await self._handle(event, owner)
        current = self.runs.get(key)
        if current and current.base:
            result.update(base_state=current.base.state, base_source=current.base.source,
                          server_ms=time.time_ns() // 1_000_000,
                          follow=current.base.snapshot())
        return result

    async def wait_policy_slot(self):
        # Only one base session may own a slot. Cancelled restarts cost no slot.
        remaining = self.next_policy - time.monotonic()
        if remaining > 0:
            await asyncio.sleep(remaining)
        self.next_policy = time.monotonic() + 5

    def base_available(self):
        return not any(run.base and run.base.state in {"planning", "ready", "waiting"} for run in self.runs.values())

    async def _handle(self, event, owner):
        key = event.device_id
        run = self.runs.get(key)
        if event.event == "open":
            if event.output == "orin" and not self.speaker:
                raise Problem("当前节点未启用外接扬声器", 409)
            if run and run.run_id == event.run_id:
                raise Problem("请勿重复开启会话", 409)
            for device, old in list(self.runs.items()):
                if time.monotonic() - old.touched > 3600:
                    old.clear("close")
                    self.runs.pop(device)
            if key not in self.runs and len(self.runs) >= 32:
                raise Problem("模拟会话已满", 429)
            if event.base_follow and (not self.base_enabled or not event.camera or not owner):
                raise Problem("底座跟随需要已连接的手机相机", 409)
            if run:
                run.clear("close")
            plan, source = self.plan()
            speaker = self.speaker if event.output == "orin" else None
            self.runs[key] = Simulation(event, plan, source, speaker)
            if event.base_follow:
                current = self.runs[key]
                current.base = BaseFollow(owner, self.wait_policy_slot, self.base_available)
            return dict(mode=event.output, source=source, plan=plan.model_dump(), commands=[])
        if not run:
            raise Problem("模拟会话不存在", 409)
        # Switch only at a turn boundary, never halfway through a card or gesture.
        if (run.run_id == event.run_id and event.event in {"activate", "report"}
                and run.source == "warming" and self.planning.done()):
            run.plan, run.source = self.planning.result()
        commands = await run.process(event, self.node.agenda)
        if event.event == "play":
            return dict(mode=run.mode, stage=run.stage, commands=[], playback=commands)
        return dict(mode=run.mode, stage=run.stage, commands=commands, source=run.source,
                    plan=run.plan.model_dump(),
                    **({"card_seq": event.seq} if run.speaker and event.event in {"report", "card"} else {}),
                    **({"agenda": run.agenda} if event.event == "report" else {}))
