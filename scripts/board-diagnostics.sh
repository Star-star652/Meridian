#!/bin/bash
# Read metadata and probe the model API from the board.
set -eu
target=${1:-}
[[ "$target" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*@[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ ]] || exit 2

exec /usr/bin/ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=5 \
  -o ControlPath=none -o ServerAliveInterval=3 -o ServerAliveCountMax=1 "$target" python3 - <<'PY'
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit
import urllib.request


def tunnel_peer(port):
    try:
        listener = subprocess.check_output(
            ["ss", "-H", "-ltnp", f"sport = :{port}"], text=True, timeout=1)
        owner = re.search(r'"ssh",pid=(\d+)', listener)
        if owner is None:
            return None
        args = (Path("/proc") / owner[1] / "cmdline").read_bytes().decode().strip("\0").split("\0")
        host = args[-1].split("@")[-1]
        return host if re.fullmatch(r"[a-zA-Z0-9_.:-]+", host) else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def peer_name(host):
    if not host:
        return None
    try:
        status = json.loads(subprocess.check_output(["tailscale", "status", "--json"], timeout=1))
        for peer in (status.get("Peer") or {}).values():
            if host in (peer.get("TailscaleIPs") or []):
                return peer.get("DNSName", "").split(".")[0] or None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


class RefuseRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def model_status():
    config = json.loads((Path.home() / ".openclaw-ambient-course/openclaw.json").read_text())
    agents = config.get("agents", {})
    agent = next((item for item in agents.get("list", []) if item.get("id") == "ambient-calendar"), {})
    selection = agent.get("model") or agents.get("defaults", {}).get("model")
    if isinstance(selection, dict):
        selection = selection.get("primary")
    if not isinstance(selection, str) or "/" not in selection:
        return {"status": "unverified"}
    provider_id, model = selection.split("/", 1)
    provider = config.get("models", {}).get("providers", {}).get(provider_id, {})
    result = {"model": model, "status": "unverified"}
    address = urlsplit(provider.get("baseUrl", ""))
    if address.scheme not in {"http", "https"} or not address.hostname or address.username or address.password:
        return result
    port = address.port or (443 if address.scheme == "https" else 80)
    host = f"[{address.hostname}]" if ":" in address.hostname else address.hostname
    result["endpoint"] = f"{address.scheme}://{host}:{port}"
    if provider.get("api") != "ollama" or address.hostname not in {"127.0.0.1", "::1", "localhost"}:
        return result
    peer = tunnel_peer(port)
    result.update(peer=peer, peerName=peer_name(peer))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), RefuseRedirects())
    try:
        url = result["endpoint"] + address.path.rstrip("/") + "/api/tags"
        with opener.open(url, timeout=2.5) as response:
            models = json.loads(response.read(512 * 1024))["models"]
        result["status"] = "reachable" if any(m.get("name") == model for m in models) else "missingModel"
    except (OSError, ValueError, KeyError, TypeError):
        result["status"] = "unreachable"
    return result


try:
    print(json.dumps(model_status()))
except (OSError, ValueError, KeyError, TypeError):
    print(json.dumps({"status": "unverified"}))
PY
