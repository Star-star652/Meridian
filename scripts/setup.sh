#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
cd "$PROJECT_ROOT"
if [[ ! -f "$APP_DIR/pyproject.toml" ]]; then
  echo '缺少原项目，请先将源码解压到 ambient_calendar_course/。' >&2
  exit 1
fi
if [[ -f "$ENV_DIR/conda-meta/history" ]]; then
  "$CONDA_BIN" env update --prefix "$ENV_DIR" --file environment.yml
else
  "$CONDA_BIN" env create --prefix "$ENV_DIR" --file environment.yml --yes
fi
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" python -m pip install -c "$PROJECT_ROOT/requirements.lock.txt" -e "$APP_DIR[audio,google]"
(
  cd "$APP_DIR/integrations/openclaw"
  "$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" npm ci --ignore-scripts --omit=optional --no-audit --no-fund
)
if [[ ! -e "$APP_DIR/.env" ]]; then
  cp "$APP_DIR/.env.example" "$APP_DIR/.env"
  chmod 600 "$APP_DIR/.env"
fi
echo 'Conda 环境与项目已准备好。启动：./scripts/run.sh；验证：./scripts/check.sh'
