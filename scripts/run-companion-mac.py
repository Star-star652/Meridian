"""Run the current Web Node on this Mac with the existing Jetson services."""
import argparse
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ambient_calendar_course"))
from ambient_calendar.config import Config
from ambient_calendar.main import create_app


@contextmanager
def board():
    # Identical native SSH identity to Meridian for Mac. All forwards are temporary.
    command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "ConnectTimeout=8", "-o", "UpdateHostKeys=no", "-o", "ExitOnForwardFailure=yes",
               "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2"]
    ports = []
    with ExitStack() as stack:
        for remote in (8000, 8002, 11436):
            sock = stack.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            ports.append(sock.getsockname()[1])
            command.extend(["-L", f"127.0.0.1:{ports[-1]}:127.0.0.1:{remote}"])
    # Read the calendar key over the private pipe, never into argv, stdout or browser storage.
    command.extend(["meridian-edge",
        "sed -n 's/^APP_TOKEN=//p' ~/meridian/ambient_calendar_course/.env; cat >/dev/null"])
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as connection:
        try:
            if not select.select([connection.stdout], [], [], 16)[0]:
                raise SystemExit("Jetson 未响应，请检查连接。")
            key = connection.stdout.readline(512).decode().strip()
            if len(key) < 24 or connection.poll() is not None:
                raise SystemExit("无法建立 Jetson 会话。")
            os.environ["MERIDIAN_SESSION_CALENDAR"] = key
            yield ports
        finally:
            os.environ.pop("MERIDIAN_SESSION_CALENDAR", None)
            connection.stdin.close()
            try:
                connection.wait(timeout=3)
            except subprocess.TimeoutExpired:
                connection.terminate()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--check", action="store_true", help="Read-only connectivity check, then exit")
    args = parser.parse_args()
    access = ROOT / "secrets/meridian-web-node-access.txt"
    if not access.exists():
        raise SystemExit("缺少本机网页节点口令文件。")
    token = access.read_text().splitlines()[-1].partition(": ")[2].strip()
    if len(token) < 24:
        raise SystemExit("网页节点口令格式不正确。")
    with board() as (calendar, web, model), tempfile.TemporaryDirectory(prefix="meridian-web-mac-") as folder:
        os.environ["MERIDIAN_SESSION_WEB"] = token
        settings = dict(name="Meridian · Jetson", assistant_enabled=True, companion_model_port=model,
            processors=[
                dict(id="whisper",name="Jetson Whisper",url=f"http://127.0.0.1:{web}",
                     roles=["speech"],token_env="MERIDIAN_SESSION_WEB"),
                dict(id="calendar-node",name="Meridian Node",url=f"http://127.0.0.1:{calendar}",
                     roles=["calendar","assistant"],token_env="MERIDIAN_SESSION_CALENDAR")],
            defaults=dict(speech="whisper", calendar="calendar-node", assistant="calendar-node"))
        with httpx.Client(trust_env=False, timeout=10) as client:
            actual = client.get(f"http://127.0.0.1:{web}/api/web-node/config",
                                headers={"Authorization":"Bearer "+token})
            actual.raise_for_status()
            settings["assistant_enabled"] = bool(actual.json().get("assistant_enabled"))
        app = create_app(Config(data_dir=Path(folder), background_workers=False, app_token=token, web_node=settings))
        if args.check:
            from fastapi.testclient import TestClient
            with TestClient(app, headers={"Authorization":"Bearer "+token}) as client:
                response = client.get("/api/web-node/agenda",params={"day":"today","processor":"calendar-node"})
                response.raise_for_status()
                print("Web Node connected. Calendar read OK. No device access or calendar changes.")
            return
        print(f"http://127.0.0.1:{args.port}/web-node/ · 使用真实日程。节点 → 播报方式 → 屏幕 + 模拟扬声器与机械臂")
        uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
