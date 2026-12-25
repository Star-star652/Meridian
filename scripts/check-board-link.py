#!/usr/bin/env python3
"""Read-only Mac-side link evidence; does not restart or reauthenticate anything."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess


def run(arguments, timeout):
    try:
        result = subprocess.run(arguments, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=timeout)
        return {"exit_code": result.returncode, "output": result.stdout.strip()}
    except subprocess.TimeoutExpired as error:
        output = error.stdout or b""
        return {"exit_code": None, "output": output.decode(errors="replace") if isinstance(output, bytes) else output,
                "timed_out": True}
    except OSError as error:
        return {"exit_code": None, "output": str(error)}


def redact(value):
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if not isinstance(value, str):
        return value
    value = re.sub(r"https://login\.tailscale\.com/\S+", "[Tailscale authorization link omitted]", value)
    return re.sub(r"tskey-[A-Za-z0-9-]+", "[key omitted]", value)


def classify(backend, peer, ping, tcp, ssh):
    if backend != "Running":
        return "local_tailscale_not_running"
    if not peer:
        return "peer_not_found"
    # Control-plane Online and data-plane reachability are separate evidence.
    ping_ok = ping.get("exit_code") == 0 or bool(re.search(r"(?m)^pong from ", ping.get("output", "")))
    if not tcp.get("ok") and not ping_ok:
        return "remote_tailnet_unreachable" if peer.get("Online") is False else "peer_data_path_unreachable"
    if not tcp.get("ok"):
        return "peer_reachable_but_ssh_port_unavailable"
    if ssh:
        text = ssh.get("output", "")
        if "requires an additional check" in text:
            return "tailscale_ssh_reauthentication_required"
        if "Host key verification failed" in text or "REMOTE HOST IDENTIFICATION HAS CHANGED" in text:
            return "ssh_host_identity_check_failed"
        if ssh.get("exit_code") == 0:
            return "ssh_command_succeeded"
        return "ssh_handshake_or_authorization_failed"
    return "ssh_tcp_reachable"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default="nvidia@meridian-edge")
    parser.add_argument("--ssh", action="store_true", help="Also attempt the read-only SSH command true")
    parser.add_argument("--output", type=Path, help="Optionally save the sanitized report")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9_][A-Za-z0-9_.-]*", args.target):
        parser.error("target must be user@hostname")
    executable = shutil.which("tailscale")
    if not executable:
        parser.error("Tailscale CLI was not found; no software has been installed")
    user, hostname = args.target.split("@", 1)
    status = run([executable, "status", "--json"], 8)
    try:
        raw = json.loads(status["output"])
    except ValueError:
        raw = {}
    peer = next((entry for entry in (raw.get("Peer") or {}).values()
                 if hostname in entry.get("TailscaleIPs", []) or hostname.rstrip(".") in {
                     entry.get("HostName"), entry.get("DNSName", "").rstrip("."), entry.get("DNSName", "").split(".")[0]}), {})
    fields = ("HostName", "DNSName", "TailscaleIPs", "Online", "LastSeen", "LastHandshake", "KeyExpiry", "Relay", "CurAddr")
    peer = {key: peer.get(key) for key in fields} if peer else {}
    ping = run([executable, "ping", "--c", "2", "--until-direct=false", "--timeout", "3s", hostname], 9)
    address = next((ip for ip in peer.get("TailscaleIPs", []) if ":" not in ip), hostname)
    try:
        with socket.create_connection((address, 22), timeout=4):
            tcp = {"ok": True, "address": address, "port": 22}
    except OSError as error:
        tcp = {"ok": False, "address": address, "port": 22, "error": str(error)}
    ssh = run(["/usr/bin/ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "ControlPath=none", "-o", "ConnectTimeout=5", args.target, "true"], 15) if args.ssh else None
    report = {"observed_at": datetime.now(timezone.utc).isoformat(), "target": args.target,
              "local_backend": raw.get("BackendState"), "local_health": raw.get("Health"),
              "peer": peer, "tailscale_ping": ping, "ssh_tcp": tcp, "ssh": ssh,
              "stage": classify(raw.get("BackendState"), peer, ping, tcp, ssh)}
    if not raw:
        report["status_error"] = status
    rendered = json.dumps(redact(report), ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
