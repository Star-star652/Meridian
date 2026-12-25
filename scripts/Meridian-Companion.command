#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
echo '使用真实 Jetson 日程。访问口令见项目 secrets/meridian-web-node-access.txt。'
echo '保持此窗口开启，按 Ctrl+C 结束本次连接。'
exec .conda-env/bin/python -B scripts/run-companion-mac.py
