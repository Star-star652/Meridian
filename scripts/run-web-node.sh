#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
require_environment
cd "$APP_DIR"
exec "$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" python -m ambient_calendar.web_node_main
