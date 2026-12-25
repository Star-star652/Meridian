#!/bin/bash
# Meridian owns stdin for the life of the session. stdout is a private startup pipe.
set -eu
umask 077
target=${1:-}
port=${2:-}
[[ "$target" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*@[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ &&
   "$port" =~ ^[0-9]{1,5}$ ]] && (( 10#$port >= 1024 && 10#$port <= 65535 )) || exit 2
port=$((10#$port))
dir=$(mktemp -d /tmp/meridian-board-session.XXXXXXXX)
board="$dir/board"
model="$dir/model"
ollama="$dir/ollama"
model_host=meridian-model
model_pid=
board_pid=
watch_pid=
options=(-o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8 -o ServerAliveInterval=20 -o ServerAliveCountMax=2)
existing=(-o BatchMode=yes -o ProxyCommand=/usr/bin/false)
cleanup() {
  if [[ -n "$watch_pid" ]]; then kill "$watch_pid" 2>/dev/null || true; wait "$watch_pid" 2>/dev/null || true; fi
  if [[ -n "$model_pid" ]]; then kill "$model_pid" 2>/dev/null || true; wait "$model_pid" 2>/dev/null || true; fi
  if [[ -n "$board_pid" ]]; then kill "$board_pid" 2>/dev/null || true; wait "$board_pid" 2>/dev/null || true; fi
  rm -f "$board" "$model" "$ollama"
  rmdir "$dir" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 1' TERM HUP INT
wait_for_master() {
  local socket=$1 host=$2 pid=$3 attempt
  for ((attempt=0; attempt<160; attempt++)); do
    kill -0 "$pid" 2>/dev/null || return 1
    if [[ -S "$socket" ]] && /usr/bin/ssh -S "$socket" -O check "$host" >/dev/null 2>&1; then return 0; fi
    sleep .1
  done
  return 1
}
/usr/bin/ssh "${options[@]}" -o ControlPersist=no -nMNT -S "$board" "$target" >/dev/null 2>&1 &
board_pid=$!
wait_for_master "$board" "$target" "$board_pid" || exit 3
for ((attempt=0; attempt<8; attempt++)); do
  if /usr/bin/ssh -S "$board" -O forward -L "127.0.0.1:$port:127.0.0.1:8000" "$target" >/dev/null 2>&1; then break; fi
  port=$((49152 + RANDOM % 16384))
done
(( attempt < 8 )) || exit 4
token=$(/usr/bin/ssh "${existing[@]}" -S "$board" -nT "$target" "sed -n 's/^APP_TOKEN=//p' ~/meridian/ambient_calendar_course/.env") || exit 5
[[ -n "$token" && "$token" != *$'\n'* ]] || exit 5
printf '%s\n%s\n' "$port" "$token"
unset token
exec 1>&-

if [[ "$target" == nvidia@meridian-edge ]]; then
  if ! /usr/bin/ssh "${existing[@]}" -S "$board" -nT "$target" 'curl --max-time 4 -fsS http://127.0.0.1:11436/api/tags >/dev/null || curl --max-time 4 -fsS http://127.0.0.1:11435/api/tags >/dev/null' 2>/dev/null; then
    /usr/bin/ssh "${options[@]}" -o ControlPersist=no -o ExitOnForwardFailure=yes -nMNT -S "$model" \
      -L "$ollama:127.0.0.1:11434" "$model_host" >/dev/null 2>&1 &
    model_pid=$!
    if wait_for_master "$model" "$model_host" "$model_pid"; then
      /usr/bin/ssh -S "$board" -O forward -R "127.0.0.1:11435:$ollama" "$target" >/dev/null 2>&1 || true
    fi
  fi
fi
# Closing the app closes this pipe. A dead SSH master also ends the helper.
exec 3<&0
( IFS= read -r _ <&3 || true; kill "$board_pid" 2>/dev/null || true ) &
watch_pid=$!
wait "$board_pid" || true
board_pid=
