"""Mac model session over SSH. No network listener or key on the board."""
import json
import os
import re
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import threading
import time

import httpx
from dotenv import dotenv_values

from . import deepseek as ds

READY = b"MERIDIAN_DEEPSEEK_V1\n"


def serve(path, incoming, outgoing, *, motion=False):
    """Relay one request at a time, and withdraw the socket on SSH EOF."""
    os.umask(0o177)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        try:
            listener.listen(1)
            outgoing.write(READY)
            outgoing.flush()
            while True:
                ready, _, _ = select.select([incoming, listener], [], [])
                if incoming in ready:
                    return
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(5)
                    with conn.makefile("rb") as stream:
                        line = stream.readline(ds.LIMIT)
                    if line.startswith(b"MOTION_V1"):
                        request = ds.MOTION_REQUEST.fullmatch(line)
                        if not motion or not request or int(request[2]) <= time.monotonic_ns():
                            continue
                        line += b"\n"
                    elif not line.endswith(b"\n"):
                        continue
                    outgoing.write(line)
                    outgoing.flush()
                    if not select.select([incoming], [], [], 23)[0]:
                        return
                    reply = incoming.readline(ds.LIMIT)
                    if not reply.endswith(b"\n"):
                        return
                    try:
                        conn.sendall(reply)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
        finally:
            path.unlink(missing_ok=True)


def board():
    def stop(*_):
        raise SystemExit(0)
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, stop)
    token = dotenv_values(".env")["APP_TOKEN"]
    result = httpx.get("http://127.0.0.1:8000/api/state", trust_env=False,
                       headers={"Authorization": "Bearer " + token}).json()["integration"]
    if not result.get("deepseek_ready") or result["engine"] != "openclaw":
        raise SystemExit("日程服务尚未准备好或已有演示会话。")
    serve(ds.SOCKET, sys.stdin.buffer, sys.stdout.buffer, motion=os.getenv("MERIDIAN_MOTION_V1") == "1")


class _MotionSlot:
    """One optional background call. Calendar traffic never waits for the policy HTTP call."""
    def __init__(self):
        self.request_id = None
        self.result = {}

    def handle(self, request, client, key):
        operation, request_id = request.groups()
        if operation == b"start" and request_id != self.request_id:
            if self.result is None:
                return {}
            self.request_id = request_id
            self.result = None

            def fetch():
                result = {}
                try:
                    result = ds.motion_completion(client, key)
                finally:
                    self.result = result

            try:
                threading.Thread(target=fetch, daemon=True).start()
            except RuntimeError:
                self.result = {}
        if request_id != self.request_id:
            return {}
        return "pending" if self.result is None else self.result


def relay(child, client, key, managed, complete=ds.completion):
    # The app owns stdin. EOF ends only this session, even if the app crashes.
    # Finish an in-flight request before switching back to Ollama.
    motion = _MotionSlot()
    while True:
        if managed:
            ready, _, _ = select.select([sys.stdin.buffer, child.stdout], [], [])
            if sys.stdin.buffer in ready:
                return
        line = child.stdout.readline(ds.LIMIT)
        if not line:
            raise SystemExit("DISCONNECTED")
        begin = time.monotonic()
        # The normal completion callback may read personal memory. Keep policy requests separate.
        request = ds.MOTION_REQUEST.fullmatch(line.removesuffix(b"\n"))
        result = motion.handle(request, client, key) if request else complete(client, key, json.loads(line))
        child.stdin.write(json.dumps(result).encode() + b"\n")
        child.stdin.flush()
        if request:
            continue
        if managed:
            print("REQUEST_FAILED" if result.get("error") else "REQUEST_OK", flush=True)
        else:
            print(result.get("error", "模型已返回"), f"{time.monotonic()-begin:.2f} 秒", flush=True)


def run(target="meridian-edge", *, managed=False, complete=ds.completion):
    if not re.fullmatch(r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9_][a-zA-Z0-9_.-]*", target):
        raise SystemExit("HOST")
    key_path = Path(__file__).resolve().parents[2] / "secrets/deepseek.env"
    if not key_path.is_file() or key_path.is_symlink() or key_path.stat().st_mode & 0o077:
        raise SystemExit("KEY" if managed else "请检查 secrets/deepseek.env，文件权限应为 600。")
    key = dotenv_values(key_path, interpolate=False).get("DEEPSEEK_API_KEY")
    if not key or not key.isascii() or any(c.isspace() for c in key):
        raise SystemExit("KEY" if managed else "请在 secrets/deepseek.env 填写 DEEPSEEK_API_KEY。")
    command = ["/usr/bin/ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=10",
               "-o", "ServerAliveCountMax=2", target,
               "cd ~/meridian/ambient_calendar_course && export MERIDIAN_MOTION_V1=1 && "
               "exec ../.conda-env/bin/python -B -m ambient_calendar.deepseek_link --board"]
    if not managed:
        print("新提交的日程转写发送到 DeepSeek。修改日程时可能附带已有事项摘要。")
        print("Mac 和手机共用此模式。按 Control+C 退出，后续请求恢复本地处理。")
    with httpx.Client(trust_env=False, timeout=18) as client:
        auth = client.get("https://api.deepseek.com/models", headers={"Authorization": "Bearer " + key}, timeout=8)
        if auth.status_code != 200 or ds.MODEL not in [m["id"] for m in auth.json()["data"]]:
            if managed:
                raise SystemExit("AUTH" if auth.status_code in (200, 401, 403) else "NETWORK")
            raise SystemExit(f"模型权限检查失败，HTTP {auth.status_code}。未切换。")
        if managed and select.select([sys.stdin.buffer], [], [], 0)[0]:
            return
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True) as child:
            try:
                watch = [child.stdout, sys.stdin.buffer] if managed else [child.stdout]
                readable = select.select(watch, [], [], 14)[0]
                if sys.stdin.buffer in readable:
                    return
                if not readable or child.stdout.readline() != READY:
                    raise SystemExit("BOARD" if managed else "连接失败，请检查 Jetson 日程服务版本及 SSH。")
                print("READY" if managed else f"已连接 · {ds.MODEL} · 非思考模式", flush=True)
                relay(child, client, key, managed, complete)
            finally:
                child.stdin.close()
                try:
                    child.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    child.terminate()


def main(complete=ds.completion):
    managed = sys.argv[1:2] == ["--app"]
    try:
        if sys.argv[1:] == ["--board"]:
            board()
        elif managed:
            run(sys.argv[2], managed=True, complete=complete)
        else:
            run()
    except SystemExit as exc:
        if managed:
            print(exc.code, flush=True)
        raise
    except KeyboardInterrupt:
        print("演示已结束。")
    except (OSError, ValueError, KeyError, httpx.HTTPError):
        if managed:
            print("NETWORK", flush=True)
        raise SystemExit("连接或配置异常，请检查网络、密钥文件与日程服务。") from None


if __name__ == "__main__":
    main()
