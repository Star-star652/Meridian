#!/usr/bin/env bash
# Run pure regressions against real sources; no app launch or personal data.
set -euo pipefail
cd "$(dirname "$0")"

check_dir="$(mktemp -d "${TMPDIR:-/tmp}/calendar-macos-checks.XXXXXX")"
trap 'rm -rf "$check_dir"' EXIT

xcrun swiftc -swift-version 5 -parse-as-library \
  -target "$(uname -m)-apple-macosx13.0" \
  -module-cache-path "$check_dir/ModuleCache" \
  -module-name AgendaClockChecks \
  Sources/CalendarMac/BoardSession.swift Sources/CalendarMac/ModelService.swift Sources/CalendarMac/CalendarStore.swift \
  Sources/CalendarMac/AgendaViews.swift \
  Sources/CalendarMac/MeridianTheme.swift \
  Sources/CalendarMac/DateAndTimePicker.swift \
  Tests/AgendaClockChecks.swift \
  -o "$check_dir/agenda-clock-checks"

"$check_dir/agenda-clock-checks"

xcrun swiftc -swift-version 5 -parse-as-library \
  -target "$(uname -m)-apple-macosx13.0" \
  -module-cache-path "$check_dir/ModuleCache" \
  Sources/CalendarMac/ModelService.swift Tests/ModelServiceChecks.swift \
  -o "$check_dir/model-service-checks"
"$check_dir/model-service-checks"

xcrun swiftc -swift-version 5 -parse-as-library \
  -target "$(uname -m)-apple-macosx13.0" \
  -module-cache-path "$check_dir/ModuleCache" \
  Sources/CalendarMac/BoardSession.swift Sources/CalendarMac/ModelService.swift Sources/CalendarMac/CalendarStore.swift \
  Sources/CalendarMac/Obsidian*.swift Tests/Obsidian*Checks.swift \
  -o "$check_dir/obsidian-checks"
"$check_dir/obsidian-checks"

xcrun swiftc -swift-version 5 -parse-as-library \
  -target "$(uname -m)-apple-macosx13.0" \
  -module-cache-path "$check_dir/ModuleCache" \
  Sources/CalendarMac/BoardSession.swift Sources/CalendarMac/ModelService.swift Sources/CalendarMac/CalendarStore.swift \
  Sources/CalendarMac/NativeAudioRecorder.swift Sources/CalendarMac/VoiceReplies.swift Sources/CalendarMac/PersonalMemory.swift \
  Tests/NativeAudioChecks.swift Tests/VoiceResponseChecks.swift \
  -o "$check_dir/native-audio-checks"
"$check_dir/native-audio-checks"
