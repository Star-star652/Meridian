from contextlib import asynccontextmanager
from datetime import timedelta
import hmac
from pathlib import Path
from urllib.parse import urlsplit
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from .config import Config
from .audio import BROWSER_AUDIO_MAX_BYTES, SpeechLanguage
from .schemas import AmbientInput, ItemCreate, ItemPatch, SeriesEnd, TranscriptInput, VersionInput, WeeklySeriesCreate, iso, utc_now
from .service import CalendarService, Problem
from .web_node import SESSION_COOKIE, WebNode, install_web_node_routes


def create_app(config: Config | None = None):
    config = config or Config.from_env()
    service = CalendarService(config)
    web_node = WebNode(config, service)

    @asynccontextmanager
    async def lifespan(app):
        try:
            await service.start()
            yield
        finally:
            await web_node.stop()
            await service.stop()

    app = FastAPI(title="Meridian", version="0.1.0", lifespan=lifespan)
    app.state.service = service
    app.state.web_node = web_node
    assets = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=assets), name="static")
    install_web_node_routes(app, web_node)

    @app.middleware("http")
    async def access_control(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            if origin and (urlsplit(origin).netloc != request.url.netloc or urlsplit(origin).scheme != request.url.scheme):
                return JSONResponse({"detail": "不接受跨站调用"}, status_code=403)
            if config.app_token:
                supplied = request.headers.get("authorization", "")
                header_ok = hmac.compare_digest(supplied, "Bearer " + config.app_token)
                scoped_session = (request.url.path.startswith("/api/web-node/")
                    and not (request.url.path == "/api/web-node/session" and request.method == "POST")
                    and web_node.authenticate_session(request.cookies.get(SESSION_COOKIE)))
                if not (header_ok or scoped_session):
                    return JSONResponse({"detail": "请输入设备访问口令 APP_TOKEN"}, status_code=401)
            try:
                size = int(request.headers.get("content-length", "0"))
            except ValueError:
                return JSONResponse({"detail": "无效请求长度"}, status_code=400)
            limit = BROWSER_AUDIO_MAX_BYTES if request.url.path in {"/api/audio/upload", "/api/web-node/transcriptions"} else 65536
            if size < 0:
                return JSONResponse({"detail": "无效请求长度"}, status_code=400)
            if size > limit:
                return JSONResponse({"detail": "单次请求内容过大"}, status_code=413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Problem)
    async def problem_handler(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(ValidationError)
    @app.exception_handler(RequestValidationError)
    async def validation_handler(request, exc):
        errors = exc.errors()
        detail = "；".join(".".join(str(v) for v in e["loc"]) + " " + e["msg"] for e in errors)
        return JSONResponse({"detail": detail[:1200]}, status_code=422)

    @app.get("/")
    async def index():
        return FileResponse(assets / "index.html")

    @app.get("/web-node")
    @app.get("/web-node/")
    async def web_node_index():
        return FileResponse(assets / "web-node" / "index.html")

    @app.get("/web-node/sw.js")
    async def web_node_worker():
        return FileResponse(assets / "web-node" / "sw.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/web-node/"})

    @app.get("/health")
    async def health():
        return {"ok": True, "version": "0.1.0"}

    @app.get("/api/state")
    async def state():
        return dict(service.state(), web_nodes=web_node.device_list())

    @app.get("/api/transcripts/{transcript_id}")
    async def transcript_status(transcript_id: UUID):
        return await web_node.request_status(transcript_id, "local")

    @app.get("/api/transcripts")
    async def older_transcripts(before: str):
        return service.conversation_rows(before=before)

    @app.post("/api/transcripts", status_code=202)
    async def transcript(payload: TranscriptInput):
        return service.submit_transcript(payload)

    @app.post("/api/transcripts/{transcript_id}/retry")
    async def retry_transcript(transcript_id: str):
        with service.db.transaction():
            row = service.db.one("SELECT status FROM transcripts WHERE id=?", (transcript_id,))
            if not row:
                raise Problem("语句不存在", 404)
            if row["status"] not in {"error", "dispatched"}:
                raise Problem("只可重试失败或未收到完成回执的语句", 409)
            service.db.execute("""UPDATE transcripts
                SET status='queued', error='', started_at=NULL, finished_at=NULL, run_id=NULL, retry_count=retry_count+1
                WHERE id=?""", (transcript_id,))
        return {"ok": True}

    @app.post("/api/items", status_code=201)
    async def create_item(payload: ItemCreate, default_reminder: bool = True):
        return service.create_item(payload, default_reminder=default_reminder)

    @app.post("/api/series", status_code=201)
    async def create_weekly_series(payload: WeeklySeriesCreate):
        return service.create_weekly_series(payload)

    @app.post("/api/series/{series_id}/end")
    async def end_weekly_series(series_id: str, payload: SeriesEnd):
        return service.end_weekly_series(series_id, payload.from_week)

    @app.patch("/api/items/{item_id}")
    async def update_item(item_id: str, payload: ItemPatch):
        return service.update_item(item_id, payload)

    @app.post("/api/items/{item_id}/cancel")
    async def cancel_item(item_id: str, payload: VersionInput):
        return service.end_item(item_id, payload.expected_version, "cancelled")

    @app.post("/api/items/{item_id}/complete")
    async def complete_item(item_id: str, payload: VersionInput):
        return service.end_item(item_id, payload.expected_version, "completed")

    @app.post("/api/history/{history_id}/undo")
    async def undo(history_id: str):
        return service.undo(history_id)

    @app.post("/api/notifications/{notification_id}/ack")
    async def acknowledge(notification_id: str):
        cursor = service.db.execute("UPDATE notifications SET acknowledged=1 WHERE id=?", (notification_id,))
        if not cursor.rowcount:
            raise Problem("提醒不存在", 404)
        return {"ok": True}

    @app.post("/api/tools/{name}")
    async def invoke_tool(name: str, arguments: dict):
        if not config.app_token:
            raise Problem("启用 OpenClaw 工具前请配置 APP_TOKEN", 503)
        return service.apply_tool(name, arguments)

    @app.post("/api/audio/ambient")
    async def ambient(payload: AmbientInput):
        try:
            await service.audio.set_ambient(payload.enabled)
        except (RuntimeError, ValueError, OSError) as exc:
            raise Problem(str(exc), 503) from exc
        return service.audio.status()

    @app.post("/api/audio/ptt/start")
    async def ptt_start():
        try:
            await service.audio.ptt_start()
        except (RuntimeError, ValueError, OSError) as exc:
            raise Problem(str(exc), 503) from exc
        return service.audio.status()

    @app.post("/api/audio/ptt/stop")
    async def ptt_stop():
        try:
            await service.audio.ptt_stop()
        except RuntimeError as exc:
            raise Problem(str(exc), 503) from exc
        return service.audio.status()

    @app.post("/api/audio/upload", status_code=202)
    async def upload_audio(request: Request, mode: Literal["passive", "ptt"],
                           recorded_at: str, request_id: UUID, language: SpeechLanguage = "zh"):
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "audio/wav":
            raise Problem("请上传 audio/wav 格式的原始请求体", 415)
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > BROWSER_AUDIO_MAX_BYTES:
                raise Problem("音频不得超过 1 MiB", 413)
            data.extend(chunk)
        return service.submit_browser_audio(bytes(data), mode, recorded_at, request_id, language)

    @app.post("/api/sync")
    async def sync():
        return await service.sync_once(force=True)

    @app.post("/api/demo/reminder")
    async def demo_reminder():
        if config.engine != "demo" or config.calendar_mode != "local":
            raise Problem("快速提醒测试仅用于本地规则演示模式", 409)
        due = iso(utc_now() + timedelta(seconds=20))
        return service.create_item(ItemCreate(kind="task", title="20 秒真实提醒测试", due_at=due,
                                             source_text="用户点击快速提醒测试"))

    return app
