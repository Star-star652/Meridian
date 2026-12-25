#!/usr/bin/env bash
set -euo pipefail
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR="$PROJECT_ROOT/ambient_calendar_course"
ENV_DIR="$PROJECT_ROOT/.conda-env"

if [[ -n "${CONDA_EXE:-}" && -x "$CONDA_EXE" ]]; then
  CONDA_BIN="$CONDA_EXE"
elif command -v conda >/dev/null 2>&1; then
  CONDA_BIN="$(command -v conda)"
elif [[ -x /opt/homebrew/Caskroom/miniconda/base/bin/conda ]]; then
  CONDA_BIN=/opt/homebrew/Caskroom/miniconda/base/bin/conda
else
  echo '未找到 Conda。请先启用 Miniconda，或设置 CONDA_EXE 为 conda 的绝对路径。' >&2
  exit 1
fi

require_environment() {
  if [[ ! -f "$ENV_DIR/conda-meta/history" ]]; then
    echo '项目 Conda 环境不存在，请先运行 ./scripts/setup.sh。' >&2
    exit 1
  fi
}
