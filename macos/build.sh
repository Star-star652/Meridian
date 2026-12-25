#!/usr/bin/env bash
# Build a Finder-launchable native app with Apple's Command Line Tools.
set -euo pipefail
cd "$(dirname "$0")"
output="${MERIDIAN_BUILD_DIR:-$PWD/build}"
app_name="Meridian.app"
bundle="$output/$app_name"
mkdir -p "$output" "$output/ModuleCache"
stage="$(mktemp -d "$output/staging.XXXXXX")"
trap 'rm -rf "$stage"' EXIT
staged_bundle="$stage/$app_name"
contents="$staged_bundle/Contents"
mkdir -p "$contents/MacOS" "$contents/Resources"

xcrun swiftc -swift-version 5 -parse-as-library -O \
  -target "$(uname -m)-apple-macosx13.0" \
  -module-cache-path "$output/ModuleCache" \
  -module-name CalendarMac Sources/CalendarMac/*.swift \
  -o "$contents/MacOS/CalendarMac"
cp ../scripts/board-session.sh "$contents/Resources/board-session.sh"
cp ../scripts/board-diagnostics.sh "$contents/Resources/board-diagnostics.sh"
cp Resources/Info.plist "$contents/Info.plist"
cp Resources/CalendarIcon.icns "$contents/Resources/CalendarIcon.icns"
cp Resources/MeridianMark.png "$contents/Resources/MeridianMark.png"
cp Resources/MeridianMenuTemplate.png Resources/MeridianMenuTemplate@2x.png "$contents/Resources/"
plutil -lint "$contents/Info.plist" >/dev/null
codesign --force --sign - "$staged_bundle"
codesign --verify --strict "$staged_bundle"
mkdir -p "$bundle"
/usr/bin/ditto "$staged_bundle" "$bundle"
codesign --verify --strict "$bundle"
# Finder and Launch Services use the bundle's modification date to refresh its presentation.
touch "$bundle"
echo "$bundle"
