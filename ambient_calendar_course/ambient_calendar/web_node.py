"""Meridian Web Node: bounded ASR-only ingress, device leases and read-only agenda.

No startup/probe calls a model. OpenClaw dispatch is a separate, default-off API.
Camera pixels leave the phone only for an explicitly paired, temporary preview.
"""
import asyncio
from datetime import date, datetime, time, timedelta
import hashlib
import hmac
import os
import re
import secrets
import time as clock
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import Field, field_validator

from .audio import BROWSER_AUDIO_MAX_BYTES
from .companion import Companion, CompanionEvent, Target
from .schemas import StrictModel, TranscriptInput, iso, utc_now
from .service import Problem

SESSION_COOKIE = "meridian_web_session"
SESSION_SECONDS = 7 * 86400


class WebSessionInput(StrictModel):
    device_id: UUID
    name: str = Field(default="手机", min_length=1, max_length=64)


class FollowHealth(StrictModel):
    """Phone timing and packet counts only. Never a source of motion input."""
    rtt_ms: int | None = Field(default=None, ge=0, le=60000, strict=True)
    scan_ms: int | None = Field(default=None, ge=0, le=60000, strict=True)
    synced: bool = Field(strict=True)
    detected: int = Field(ge=0, le=2**31-1, strict=True)
    submitted: int = Field(ge=0, le=2**31-1, strict=True)


class Heartbeat(StrictModel):
    device_id: UUID
    follow_run: UUID | None = None
    name: str = Field(default="手机", min_length=1, max_length=64)
    phase: str = Field(default="prepare", max_length=32, pattern=r"^[a-z_]+$")
    presence: str = Field(default="absent", pattern=r"^(absent|acquiring|present|multiple|lost|disabled)$")
    camera: bool = False
    microphone: bool = False
    target: Target | None = None
    follow_health: FollowHealth | None = None


class WebRequest(StrictModel):
    text: str = Field(min_length=1, max_length=8000)
    recorded_at: str
    request_id: UUID
    processor: str = "local"


class AgendaQuestion(StrictModel):
    text: str = Field(min_length=1, max_length=320)
    recorded_at: str = Field(min_length=1, max_length=48)
    processor: str = Field(default="local", max_length=48)

    @field_validator("recorded_at")
    @classmethod
    def valid_anchor(cls, value):
        return iso(value)


def agenda_for(items, day, recorded_at, timezone):
    zone = ZoneInfo(timezone)
    anchor = datetime.fromisoformat(iso(recorded_at or utc_now())).astimezone(zone)
    if day in {"today", "tomorrow", "day_after_tomorrow"}:
        selected = anchor.date() + timedelta(days={"today": 0, "tomorrow": 1, "day_after_tomorrow": 2}[day])
    else:
        selected = date.fromisoformat(day)
    start = datetime.combine(selected, time.min, zone)
    end = datetime.combine(selected + timedelta(days=1), time.min, zone)
    result = []
    for item in items:
        if item.get("status") not in {"active", "needs_clarification"}:
            continue
        begins = item.get("start_at") if item["kind"] == "event" else item.get("due_at")
        stamp = datetime.fromisoformat(iso(begins)).astimezone(zone) if begins else None
        finishes = item.get("end_at")
        finish = datetime.fromisoformat(iso(finishes)).astimezone(zone) if finishes else stamp
        matches = (stamp < end and (finish > start if item["kind"] == "event" else stamp >= start)) if stamp and finish else item.get("scheduled_date") == selected.isoformat()
        if matches:
            result.append({key: item.get(key) for key in (
                "id", "kind", "title", "status", "start_at", "end_at", "due_at", "scheduled_date")})
    result.sort(key=lambda item: (item.get("start_at") or item.get("due_at") or "9999", item["id"]))
    return {"date": selected.isoformat(), "timezone": timezone, "items": result,
            "generated_at": iso(utc_now())}


class WebNode:
    def __init__(self, config, service, *, transport=None):
        self.config, self.service, self.transport = config, service, transport
        self.settings = config.web_node
        self.processors = {}
        for entry in self.settings.get("processors", []):
            identifier = entry.get("id", "")
            url = urlsplit(entry.get("url", ""))
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", identifier) or identifier in {"local", *self.processors}:
                raise ValueError("网页处理节点 ID 无效或重复")
            if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in {"", "/"}:
                raise ValueError("网页处理节点 URL 必须是无凭据的 HTTP(S) 源地址")
            if not set(entry.get("roles", [])) <= {"speech", "calendar", "assistant"}:
                raise ValueError("网页处理节点角色无效")
            self.processors[identifier] = dict(entry, url=entry["url"].rstrip("/"))
        if len(self.processors) > 16:
            raise ValueError("处理节点最多16个")
        for role, identifier in self.settings.get("defaults", {}).items():
            if role not in {"speech", "calendar", "assistant"}:
                raise ValueError("默认处理节点角色无效")
            self.processor(identifier, role)
        self.jobs, self.tasks, self.devices = {}, {}, {}
        self.companion = Companion(self)
        self.service.db.execute("""CREATE TABLE IF NOT EXISTS web_sessions (
            digest TEXT PRIMARY KEY, device_id TEXT NOT NULL, name TEXT NOT NULL,
            created_at REAL NOT NULL, expires_at REAL NOT NULL)""")
        self.service.db.execute("""CREATE TABLE IF NOT EXISTS web_request_receipts (
            request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
            processor TEXT NOT NULL, transcript_id TEXT, created_at REAL NOT NULL)""")

    def session_digest(self, token):
        return hmac.new(self.config.app_token.encode(), token.encode(), hashlib.sha256).hexdigest()

    def authenticate_session(self, token):
        if not token or not self.config.app_token or len(token) > 128:
            return False
        row = self.service.db.one("SELECT expires_at FROM web_sessions WHERE digest=?", (self.session_digest(token),))
        return bool(row and row["expires_at"] > clock.time())

    def create_session(self, payload, previous=None):
        if not self.config.app_token:
            raise Problem("请先为节点设置访问口令", 503)
        now = clock.time()
        with self.service.db.transaction():
            self.service.db.execute("DELETE FROM web_sessions WHERE expires_at<=?", (now,))
            if previous:
                self.service.db.execute("DELETE FROM web_sessions WHERE digest=?", (self.session_digest(previous),))
            count = self.service.db.one("SELECT count(*) AS n FROM web_sessions")["n"]
            if count >= 32:
                raise Problem("已连接设备过多，请在节点上清理旧会话", 429)
            token = secrets.token_urlsafe(32)
            self.service.db.execute("INSERT INTO web_sessions VALUES(?,?,?,?,?)",
                (self.session_digest(token), str(payload.device_id), payload.name, now, now + SESSION_SECONDS))
        return token

    async def stop(self):
        await self.companion.stop()
        for task in self.tasks.values():
            task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        self.jobs.clear()
        self.tasks.clear()
        self.devices.clear()

    def public_config(self):
        audio = self.service.audio.status() if self.service.audio else {}
        defaults = self.settings.get("defaults", {})
        # A standalone relay's own DB is empty and it runs no assistant worker.
        local_roles = [role for role in ("speech", "calendar", "assistant")
                       if self.config.background_workers or defaults.get(role, "local") == "local"]
        return {"component": "Meridian Web Node", "version": "2", "node_id": self.settings.get("id", "meridian-node"),
                "name": self.settings.get("name", "Meridian Node"), "timezone": self.config.timezone,
                "assistant_enabled": bool(self.settings.get("assistant_enabled", False)),
                "defaults": defaults, "default_output": self.settings.get("default_output", "screen"),
                "processors": [{"id": "local", "name": self.settings.get("name", "Meridian Node"),
                    "roles": local_roles, "url": "same-origin",
                    "speech_available": bool(audio.get("available")), "status": "local"}] + [
                    {"id": key, "name": value.get("name", key), "roles": value.get("roles", []),
                     "url": value["url"], "status": "configured"} for key, value in self.processors.items()],
                "capabilities": {"asr_only": True, "agenda": True, "presence": True, "device_session": bool(self.config.app_token),
                    "companion_simulation": True, "independent_tracking": True,
                    "agenda_intent": self.can_interpret(defaults.get("assistant", "local")),
                    "jetson_speaker": self.companion.speaker is not None, "arm_control": False,
                    "base_follow": self.companion.base_enabled,
                    "follow_receipt": self.companion.base_enabled,
                    "follow_health": self.companion.base_enabled}}

    def processor(self, identifier, role):
        if identifier == "local":
            return None
        entry = self.processors.get(identifier)
        if not entry or role not in entry.get("roles", []):
            raise Problem("没有配置对应的处理节点", 422)
        return entry

    async def remote(self, entry, method, path, *, missing_ok=False, **kwargs):
        token = os.getenv(entry.get("token_env", ""), "")
        headers = {"Authorization": "Bearer " + token} if token else {}
        headers.update(kwargs.pop("headers", {}))
        try:
            async with httpx.AsyncClient(timeout=15, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                response = await client.request(method, entry["url"] + path, headers=headers, **kwargs)
            if missing_ok and response.status_code == 404:
                return None
            if not response.is_success:
                raise Problem(f"{entry.get('name', entry['id'])} 返回 HTTP {response.status_code}", 502)
            return response.json()
        except (httpx.RequestError, ValueError) as exc:
            raise Problem(f"无法取得 {entry.get('name', entry['id'])} 的响应", 502) from exc

    def heartbeat(self, payload):
        now = clock.monotonic()
        self.devices = {key: value for key, value in self.devices.items() if now - value["seen"] < 3600}
        if len(self.devices) >= 32 and str(payload.device_id) not in self.devices:
            raise Problem("网页节点数量已满", 429)
        metadata = payload.model_dump(mode="json", exclude={"follow_run"})
        if not payload.camera or payload.follow_health is None or not self.companion.base_enabled:
            metadata.pop("follow_health", None)
        if payload.presence != "present":
            metadata["target"] = None
        self.devices[str(payload.device_id)] = {**metadata, "seen": now, "last_seen_at": iso(utc_now())}
        result = {"ok": True, "lease_seconds": 20, "server_ms": clock.time_ns() // 1_000_000}
        # Return status on the existing heartbeat even if camera positions are
        # being discarded. Never transfer ownership or advance a control lease.
        if payload.follow_run and payload.camera:
            run = self.companion.runs.get(payload.device_id)
            if run and run.run_id == payload.follow_run and run.base:
                result.update(run.base.receipt())
        return result

    def device_list(self):
        now = clock.monotonic()
        return [{**{key: value for key, value in item.items() if key not in {"seen", "target"}},
                 "id": item["device_id"], "component": "Meridian Web Node", "online": now - item["seen"] < 20,
                 "target": item["target"] if now - item["seen"] < 1 else None,
                 "target_fresh": now - item["seen"] < 1 and item["presence"] == "present"}
                for item in self.devices.values() if now - item["seen"] < 3600]

    def receipt(self, identifier):
        job = self.jobs.get(identifier)
        if not job:
            raise Problem("转写记录已过期，请重新录制", 404)
        return {key: value for key, value in job.items() if key not in {"fingerprint", "seen", "device_id"}}

    def submit_audio(self, data, request_id, recorded_at, processor, device_id):
        from .audio import browser_audio_segment
        try:
            recorded_at = iso(recorded_at)
            browser_audio_segment(data, "passive", recorded_at, request_id)
        except (ValueError, OverflowError) as exc:
            raise Problem(str(exc), 422) from exc
        self.processor(processor, "speech")
        if processor == "local":
            try:
                self.service.audio.require_browser_input()
            except (RuntimeError, AttributeError) as exc:
                raise Problem("本节点的浏览器语音识别尚未就绪", 503) from exc
        now = clock.monotonic()
        for key in list(self.jobs):
            if self.tasks[key].done() and now - self.jobs[key]["seen"] > 600:
                self.jobs.pop(key); self.tasks.pop(key)
        fingerprint = hashlib.sha256(data + recorded_at.encode() + processor.encode() + device_id.encode()).hexdigest()
        if request_id in self.jobs:
            if self.jobs[request_id]["fingerprint"] != fingerprint:
                raise Problem("同一请求 ID 不能对应不同录音", 409)
            return self.receipt(request_id)
        pending = [job for key, job in self.jobs.items() if not self.tasks[key].done()]
        if len(pending) >= 8 or any(job["device_id"] == device_id for job in pending) or len(self.jobs) >= 128:
            raise Problem("上一段语音仍在处理，请稍后再说", 429)
        self.jobs[request_id] = {"request_id": request_id, "device_id": device_id, "processor": processor,
            "recorded_at": recorded_at, "status": "queued", "text": "", "error": "",
            "fingerprint": fingerprint, "seen": now, "updated_at": iso(utc_now())}
        self.tasks[request_id] = asyncio.create_task(self._transcribe(request_id, data), name="web-node-asr")
        return self.receipt(request_id)

    async def _transcribe(self, identifier, data):
        job = self.jobs[identifier]
        entry = self.processor(job["processor"], "speech")
        remote_pending = False
        try:
            async with asyncio.timeout(120):
                if entry:
                    remote_pending = True
                    result = await self.remote(entry, "POST", "/api/web-node/transcriptions", content=data,
                        headers={"Content-Type": "audio/wav"}, params={"request_id": identifier,
                            "recorded_at": job["recorded_at"], "device_id": job["device_id"]})
                    while result["status"] in {"queued", "transcribing"}:
                        job.update(status=result["status"], updated_at=iso(utc_now()))
                        await asyncio.sleep(.5)
                        result = await self.remote(entry, "GET", "/api/web-node/transcriptions/" + identifier)
                    if result["status"] != "done":
                        raise Problem(result.get("error") or "远端转写未完成", 502)
                    text = result["text"]
                else:
                    text = await self.service.audio.transcribe_only(data, job["recorded_at"], identifier,
                        on_started=lambda: job.update(status="transcribing", updated_at=iso(utc_now())))
            job.update(status="done", text=text)
        except asyncio.CancelledError:
            job.update(status="cancelled", error="已停止本次转写")
            if entry and remote_pending:
                try:
                    await asyncio.wait_for(self.remote(entry, "DELETE", "/api/web-node/transcriptions/" + identifier), 3)
                except Exception:
                    pass
            raise
        except Exception as exc:
            job.update(status="error", error=str(exc)[:300] or "转写超时，请重新录制")
        finally:
            job.update(updated_at=iso(utc_now()), seen=clock.monotonic())
            data = None

    async def agenda(self, day, recorded_at, processor):
        entry = self.processor(processor, "calendar")
        if entry:
            state = await self.remote(entry, "GET", "/api/state")
            items, timezone = state["items"], state["settings"]["timezone"]
        else:
            items, timezone = self.service.db.items(), self.config.timezone
        try:
            return agenda_for(items, day, recorded_at, timezone)
        except (ValueError, OverflowError) as exc:
            raise Problem("日期或录制时间无效", 422) from exc

    def can_interpret(self, processor):
        # Only the configured calendar agent and its existing model tunnel.
        # A relay pointing to another machine must never send its prompts here.
        if not self.settings.get("assistant_enabled"):
            return False
        entry = self.processor(processor, "assistant")
        if entry:
            if entry["url"] != "http://127.0.0.1:8000":
                return False
        elif self.config.engine != "openclaw":
            return False
        from .quick_event import configured
        return configured(self.config.openclaw_agent)

    async def agenda_intent(self, payload):
        if not self.can_interpret(payload.processor):
            raise Problem("当前语义节点未启用日程查询理解。", 503)
        from .agenda_intent import interpret
        return await interpret(payload.text, payload.recorded_at, self.config.timezone, self.transport)

    async def dispatch(self, payload):
        # Keep the gate before any I/O, database write or remote request.
        if not self.settings.get("assistant_enabled", False):
            raise Problem("OpenClaw 暂未启用。语音转写和日期查询仍可使用。", 503)
        entry = self.processor(payload.processor, "assistant")
        if not entry and self.config.engine != "openclaw":
            raise Problem("本机不是语义处理节点，请选择配置的 OpenClaw 节点", 503)
        incoming = TranscriptInput(text=payload.text, mode="ptt", recorded_at=payload.recorded_at,
                                   idempotency_key="web-node:" + str(payload.request_id))
        fingerprint = hashlib.sha256(incoming.text.encode() + b"\0" + incoming.recorded_at.encode()
                                     + b"\0" + payload.processor.encode()).hexdigest()
        previous = self.service.db.one("SELECT * FROM web_request_receipts WHERE request_id=?", (str(payload.request_id),))
        if previous and previous["fingerprint"] != fingerprint:
            raise Problem("同一请求 ID 不能对应不同内容", 409)
        if previous and previous["transcript_id"]:
            return await self.request_status(previous["transcript_id"], previous["processor"])
        self.service.db.execute("INSERT OR IGNORE INTO web_request_receipts VALUES(?,?,?,?,?)",
            (str(payload.request_id), fingerprint, payload.processor, None, clock.time()))
        if entry:
            result = await self.remote(entry, "POST", "/api/transcripts", json=incoming.model_dump())
        else:
            result = self.service.submit_transcript(incoming)
        self.service.db.execute("UPDATE web_request_receipts SET transcript_id=? WHERE request_id=?",
            (result["id"], str(payload.request_id)))
        return result

    async def find_receipt(self, request_id):
        row = self.service.db.one("SELECT * FROM web_request_receipts WHERE request_id=?", (str(request_id),))
        if not row:
            raise Problem("尚未找到提交回执，请核对连接与 Mac 对话动态；不要重复创建", 404)
        if row["transcript_id"]:
            return await self.request_status(row["transcript_id"], row["processor"])
        entry = self.processor(row["processor"], "assistant")
        key = "web-node:" + str(request_id)
        if entry:
            state = await self.remote(entry, "GET", "/api/state")
            result = next((r for r in state.get("transcripts", []) if r.get("idempotency_key") == key), None)
        else:
            result = self.service.db.one("SELECT * FROM transcripts WHERE idempotency_key=?", (key,))
        if not result:
            raise Problem("尚未确认是否送达，请稍后核对，避免重复提交", 404)
        self.service.db.execute("UPDATE web_request_receipts SET transcript_id=? WHERE request_id=?",
            (result["id"], str(request_id)))
        return await self.request_status(result["id"], row["processor"])

    async def request_status(self, identifier, processor):
        # FastAPI parses paths as UUIDs. CalendarService stores UUID.hex without dashes.
        ids = (UUID(str(identifier)).hex, str(UUID(str(identifier))))
        entry = self.processor(processor, "assistant")
        if entry:
            result = await self.remote(entry, "GET", "/api/transcripts/" + str(identifier), missing_ok=True)
            if result is None:
                # Support the already-running calendar Node without restarting it.
                state = await self.remote(entry, "GET", "/api/state")
                result = next((r for r in state.get("transcripts", []) if r.get("id") in ids), None)
            if result is None:
                raise Problem("请求不存在或已不在近期记录中，请在 Mac 对话动态核对", 404)
            return {key: result.get(key) for key in (
                "id", "status", "result", "error", "actions", "recorded_at", "created_at", "started_at", "finished_at")}
        row = self.service.db.one("SELECT * FROM transcripts WHERE id IN (?,?)", ids)
        if not row:
            raise Problem("请求不存在", 404)
        return dict(row, actions=self.service.transcript_actions(row["id"]))


def install_web_node_routes(app, node):
    from .viewfinder import install_viewfinder
    receiver = install_viewfinder(app, node, SESSION_COOKIE)

    @app.post("/api/web-node/session")
    async def connect_session(payload: WebSessionInput, request: Request):
        token = node.create_session(payload, request.cookies.get(SESSION_COOKIE))
        response = JSONResponse({"ok": True, "expires_in": SESSION_SECONDS})
        response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                            secure=request.url.scheme == "https", samesite="strict", path="/api/web-node/")
        return response

    @app.delete("/api/web-node/session")
    async def disconnect_session(request: Request):
        token = request.cookies.get(SESSION_COOKIE)
        if token:
            digest = node.session_digest(token)
            for run in node.companion.runs.values():
                if run.base and run.base.owner == digest:
                    run.clear("close")
            node.service.db.execute("DELETE FROM web_sessions WHERE digest=?", (digest,))
        response = JSONResponse({"ok": True})
        response.delete_cookie(SESSION_COOKIE, path="/api/web-node/")
        return response

    @app.get("/api/node")
    async def identity():
        return node.public_config()

    @app.get("/api/web-node/config")
    async def configuration():
        return node.public_config()

    @app.post("/api/web-node/heartbeat")
    async def heartbeat(payload: Heartbeat):
        return node.heartbeat(payload)

    @app.post("/api/web-node/companion")
    async def companion_event(payload: CompanionEvent, request: Request):
        # An ordinary authenticated phone may not take over another phone's run.
        owner = None
        run = node.companion.runs.get(payload.device_id)
        if payload.base_follow or (run and run.base and run.base.state != "off"):
            cookie = request.cookies.get(SESSION_COOKIE)
            if cookie:
                owner = node.session_digest(cookie)
                row = node.service.db.one("SELECT device_id,expires_at FROM web_sessions WHERE digest=?", (owner,))
                if not row or row["device_id"] != str(payload.device_id) or row["expires_at"] <= clock.time():
                    raise Problem("请重新连接本机", 403)
            elif node.config.app_token and hmac.compare_digest(
                    request.headers.get("authorization", ""), "Bearer " + node.config.app_token):
                owner = "app"
        if payload.event != "play":
            result = await node.companion.handle(payload, owner)
            if (payload.event == "seen" and run and run.base and
                    run.base.state == "ready" and run.base.owner == owner):
                # Same receive-only telemetry as the Mac viewer. Do not open
                # the camera sharing path, or infer motion from a delivery.
                result["motion"] = receiver.snapshot(since_ns=run.base.opened_ns)["state"]
            return result
        # A disconnected or backgrounded phone cannot leave speech playing.
        task = asyncio.create_task(node.companion.handle(payload, owner))
        try:
            while not task.done():
                if await request.is_disconnected():
                    raise Problem("播报已中止", 409)
                await asyncio.wait([task], timeout=.2)
            return await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    @app.get("/api/web-node/companion/{device_id}")
    async def companion_status(device_id: UUID):
        return node.companion.status(device_id)

    @app.get("/api/web-nodes")
    async def devices():
        return {"devices": node.device_list()}

    @app.post("/api/web-node/transcriptions", status_code=202)
    async def transcription(request: Request, request_id: UUID, recorded_at: str,
                            device_id: UUID, processor: str = "local"):
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "audio/wav":
            raise Problem("请上传 audio/wav", 415)
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > BROWSER_AUDIO_MAX_BYTES:
                raise Problem("音频不得超过 1 MiB", 413)
            data.extend(chunk)
        return node.submit_audio(bytes(data), str(request_id), recorded_at, processor, str(device_id))

    @app.get("/api/web-node/transcriptions/{identifier}")
    async def transcription_status(identifier: UUID):
        return node.receipt(str(identifier))

    @app.delete("/api/web-node/transcriptions/{identifier}")
    async def cancel_transcription(identifier: UUID):
        node.receipt(str(identifier))
        task = node.tasks[str(identifier)]
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            node.jobs[str(identifier)].update(status="cancelled", error="已停止本次转写", updated_at=iso(utc_now()))
        return node.receipt(str(identifier))

    @app.get("/api/web-node/agenda")
    async def agenda(day: str = "today", recorded_at: str | None = None, processor: str = "local"):
        return await node.agenda(day, recorded_at, processor)

    @app.post("/api/web-node/agenda-intent")
    async def agenda_intent(payload: AgendaQuestion):
        return await node.agenda_intent(payload)

    @app.post("/api/web-node/requests", status_code=202)
    async def assistant(payload: WebRequest):
        return await node.dispatch(payload)

    @app.get("/api/web-node/requests/{identifier}")
    async def request_status(identifier: UUID, processor: str = "local"):
        return await node.request_status(identifier, processor)

    @app.get("/api/web-node/receipts/{identifier}")
    async def submission_receipt(identifier: UUID):
        return await node.find_receipt(identifier)
