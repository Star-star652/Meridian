#!/usr/bin/env bash
set -euo pipefail
launch_app=false
if [[ ${1:-} == --app ]]; then
  launch_app=true
  shift
fi
if [[ $# -lt 1 || $# -gt 2 || ! "$1" =~ ^[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+$ ]]; then
  echo "用法：$0 [--app] 用户名@开发板地址 [电脑端口，默认18000]" >&2
  exit 2
fi
local_port="${2:-18000}"
if [[ ! "$local_port" =~ ^[0-9]{1,5}$ ]] || (( 10#$local_port < 1024 || 10#$local_port > 65535 )); then
  echo '电脑端口应为 1024 至 65535 的整数。' >&2
  exit 2
fi
local_port=$((10#$local_port))
if [[ "$launch_app" == true ]]; then
  bundle="$(cd "$(dirname "$0")/../macos/build" && pwd)/Meridian.app"
  if [[ ! -x "$bundle/Contents/MacOS/CalendarMac" ]] || pgrep -x CalendarMac >/dev/null; then
    echo '请确认已构建 Meridian，并先退出正在运行的 Meridian，再调用 --app。' >&2
    exit 1
  fi
  exec /usr/bin/open -W -a "$bundle" --args --board-host "$1" --board-port "$local_port"
fi
echo "保持此终端打开，然后在电脑浏览器访问 http://localhost:$local_port 。"
echo '连接会将电脑的本地端口通过 SSH 转发到开发板 127.0.0.1:8000。Ctrl+C 断开。'
exec ssh -N -T \
  -o ExitOnForwardFailure=yes \
  -o ServerAliveInterval=30 \
  -o ServerAliveCountMax=3 \
  -L "127.0.0.1:$local_port:127.0.0.1:8000" "$1"
