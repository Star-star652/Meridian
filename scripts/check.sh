#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
require_environment
cd "$APP_DIR"
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" python -m pip check
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" python -m unittest discover -s tests -v
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" node tests/test_frontend.cjs
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" node tests/test_browser_audio.cjs
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" node tests/test_web_node.cjs
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" node tests/test_web_node_runtime.cjs
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" node tests/test_finder.cjs
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" node tests/test_share_finder.cjs
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" node --experimental-strip-types tests/test_weekly_plugin.cjs
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" node --check ambient_calendar/static/app.js
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" node --check ambient_calendar/static/browser-audio.js
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" node --check ambient_calendar/static/audio-capture-worklet.js
for file in ambient_calendar/static/web-node/*.js; do
  "$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" node --check "$file"
done
"$CONDA_BIN" run --no-capture-output --prefix "$ENV_DIR" node --experimental-strip-types --check integrations/openclaw/index.ts
