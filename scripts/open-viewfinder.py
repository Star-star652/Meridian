"""Open a view-only window. The node access secret never goes to the browser."""
from pathlib import Path
import re
import os
import subprocess
import sys
import time

import httpx


ROOT = Path(__file__).resolve().parents[1]
URL = os.environ.get("MERIDIAN_WEB_URL", "").rstrip("/")
STATUS = "/api/web-node/finder/available"


def main():
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?", URL):
        sys.exit("Set MERIDIAN_WEB_URL to your trusted HTTPS origin.")
    keys = re.findall(r"[A-Za-z0-9_-]{32,}", (ROOT / "secrets/meridian-web-node-access.txt").read_text())
    if len(keys) != 1:
        sys.exit("请检查本机网页节点访问口令文件。")
    with httpx.Client(base_url=URL, trust_env=False, timeout=8,
                      headers={"Authorization": "Bearer " + keys[0]}) as node:
        previous = node.get(STATUS).raise_for_status().json()["code"]
        result = node.post("/api/viewfinder/launch").raise_for_status().json()
        ticket = result["ticket"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", ticket):
            sys.exit("取景凭据有误，请检查网页节点版本。")
        address = URL + "/static/web-node/finder.html?v=23#" + ticket
        # A one-use URL fragment is removed before the first viewer request.
        command = ["/usr/bin/open"]
        if Path("/Applications/Microsoft Edge.app").exists():
            command += ["-a", "Microsoft Edge"]
        if subprocess.run([*command, address]).returncode:
            sys.exit("未能打开取景窗，请重新运行。")
        for _ in range(25):
            time.sleep(.5)
            code = node.get(STATUS).raise_for_status().json()["code"]
            if code and code != previous:
                print(f"Mac 取景窗已连接。请在手机点「Mac 取景 · {code}」。")
                return
        sys.exit("尚未收到浏览器确认，请让取景窗保持在前台。")


if __name__ == "__main__":
    try:
        main()
    except (httpx.HTTPError, OSError, KeyError, ValueError):
        sys.exit("无法打开取景窗。请检查 Tailscale、网页节点和本机访问口令。")
