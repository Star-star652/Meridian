"""Loopback-only simulator with an isolated calendar. Never load the project's .env."""
import argparse
from datetime import datetime, timedelta
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ambient_calendar_course"))
from ambient_calendar.audio import AudioService
from ambient_calendar.config import Config
from ambient_calendar.main import create_app
from ambient_calendar.schemas import ItemCreate


async def sample_asr(self, segment):
    # Only this preview process maps the two known synthetic PCM markers to phrases.
    return {3277: "你好。", 6553: "您好，明天有什么安排？"}.get(
        int.from_bytes(segment.pcm[:2], "little", signed=True), "")


def preview(directory, model_port=0):
    app = create_app(Config(data_dir=directory, background_workers=False,
        audio={"enabled": True, "input": "browser", "whisper_backend": "server"},
        web_node={"name": "Meridian · 本机模拟", "companion_model_port": model_port}))
    today = datetime.now(ZoneInfo("Asia/Shanghai")).replace(second=0, microsecond=0)
    for day, hour, minute, title in [(0, 9, 0, "大学物理"), (0, 14, 30, "小组讨论"), (1, 10, 0, "项目周会")]:
        start = today.replace(hour=hour, minute=minute) + timedelta(days=day)
        app.state.service.create_item(ItemCreate(title=title, start_at=start.isoformat(),
            end_at=(start+timedelta(hours=1)).isoformat()), default_reminder=False)
    assets = ROOT / "design/meridian-companion/simulator"
    original = (ROOT / "ambient_calendar_course/ambient_calendar/static/web-node/index.html").read_text()

    @app.get("/simulation/")
    async def console():
        return FileResponse(assets / "index.html")

    @app.get("/simulation/phone")
    async def phone():
        return HTMLResponse(original.replace('<script src="/static/web-node/pwa.js" defer></script>', '')
            .replace('<script src="/static/web-node/app.js"', '<script src="/simulation/fixtures.js" defer></script>'
                     '<script src="/static/web-node/app.js"'))

    @app.get("/simulation/fixtures.js")
    async def fixtures():
        return FileResponse(assets / "fixtures.js", media_type="text/javascript")

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--model-port", type=int, default=0)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="meridian-companion-") as folder, patch.object(
            AudioService, "_transcribe_unlocked", sample_asr):
        print(f"联动预览 http://127.0.0.1:{args.port}/simulation/ · 示例数据，按 Ctrl+C 退出")
        uvicorn.run(preview(Path(folder), args.model_port), host="127.0.0.1", port=args.port, access_log=False)
