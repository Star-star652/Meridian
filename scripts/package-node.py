#!/usr/bin/env python3
"""Build the Jetson deployment archive from reviewed workspace paths."""

import gzip
import argparse
from pathlib import Path
import tarfile
import tempfile
import tomllib


ROOT = Path(__file__).resolve().parents[1]
APP = "ambient_calendar_course"
# An exact allowlist keeps later runtime files out of node release archives.
PACKAGE_FILES = (
    "THIRD_PARTY.md",
    "ambient_calendar_course/.env.example",
    "ambient_calendar_course/README.md",
    "ambient_calendar_course/ambient_calendar/__init__.py",
    "ambient_calendar_course/ambient_calendar/__main__.py",
    "ambient_calendar_course/ambient_calendar/agenda_intent.py",
    "ambient_calendar_course/ambient_calendar/audio.py",
    "ambient_calendar_course/ambient_calendar/base_follow.py",
    "ambient_calendar_course/ambient_calendar/companion.py",
    "ambient_calendar_course/ambient_calendar/config.py",
    "ambient_calendar_course/ambient_calendar/db.py",
    "ambient_calendar_course/ambient_calendar/deepseek.py",
    "ambient_calendar_course/ambient_calendar/deepseek_link.py",
    "ambient_calendar_course/ambient_calendar/google_calendar.py",
    "ambient_calendar_course/ambient_calendar/main.py",
    "ambient_calendar_course/ambient_calendar/meeting.py",
    "ambient_calendar_course/ambient_calendar/quick_event.py",
    "ambient_calendar_course/ambient_calendar/schemas.py",
    "ambient_calendar_course/ambient_calendar/semantic.py",
    "ambient_calendar_course/ambient_calendar/series.py",
    "ambient_calendar_course/ambient_calendar/service.py",
    "ambient_calendar_course/ambient_calendar/static/app.js",
    "ambient_calendar_course/ambient_calendar/static/audio-capture-worklet.js",
    "ambient_calendar_course/ambient_calendar/static/browser-audio.js",
    "ambient_calendar_course/ambient_calendar/static/index.html",
    "ambient_calendar_course/ambient_calendar/static/meridian-icon.png",
    "ambient_calendar_course/ambient_calendar/static/styles.css",
    "ambient_calendar_course/ambient_calendar/static/web-node/app.js",
    "ambient_calendar_course/ambient_calendar/static/web-node/brand.png",
    "ambient_calendar_course/ambient_calendar/static/web-node/character.js",
    "ambient_calendar_course/ambient_calendar/static/web-node/companion.js",
    "ambient_calendar_course/ambient_calendar/static/web-node/core.js",
    "ambient_calendar_course/ambient_calendar/static/web-node/finder.css",
    "ambient_calendar_course/ambient_calendar/static/web-node/finder.html",
    "ambient_calendar_course/ambient_calendar/static/web-node/finder.js",
    "ambient_calendar_course/ambient_calendar/static/web-node/guide.html",
    "ambient_calendar_course/ambient_calendar/static/web-node/index.html",
    "ambient_calendar_course/ambient_calendar/static/web-node/manifest.webmanifest",
    "ambient_calendar_course/ambient_calendar/static/web-node/pwa.js",
    "ambient_calendar_course/ambient_calendar/static/web-node/share-finder.js",
    "ambient_calendar_course/ambient_calendar/static/web-node/style.css",
    "ambient_calendar_course/ambient_calendar/static/web-node/sw.js",
    "ambient_calendar_course/ambient_calendar/static/web-node/vendor/SOURCES.md",
    "ambient_calendar_course/ambient_calendar/static/web-node/vendor/facefinder",
    "ambient_calendar_course/ambient_calendar/static/web-node/vendor/mediapipe-1.5.0/LICENSE",
    "ambient_calendar_course/ambient_calendar/static/web-node/vendor/mediapipe-1.5.0/NOTICE",
    "ambient_calendar_course/ambient_calendar/static/web-node/vendor/mediapipe-1.5.0/SOURCES.md",
    "ambient_calendar_course/ambient_calendar/static/web-node/vendor/mediapipe-1.5.0/vision_bundle.mjs",
    "ambient_calendar_course/ambient_calendar/static/web-node/vendor/mediapipe-1.5.0/vision_wasm_internal.js",
    "ambient_calendar_course/ambient_calendar/static/web-node/vendor/mediapipe-1.5.0/vision_wasm_internal.wasm.gz",
    "ambient_calendar_course/ambient_calendar/static/web-node/vendor/pico-LICENSE",
    "ambient_calendar_course/ambient_calendar/static/web-node/vendor/pico.js",
    "ambient_calendar_course/ambient_calendar/static/web-node/vendor/picojs-readme.md",
    "ambient_calendar_course/ambient_calendar/static/web-node/vision.js",
    "ambient_calendar_course/ambient_calendar/usb_speaker.py",
    "ambient_calendar_course/ambient_calendar/viewfinder.py",
    "ambient_calendar_course/ambient_calendar/voice_intent.py",
    "ambient_calendar_course/ambient_calendar/web_node.py",
    "ambient_calendar_course/ambient_calendar/web_node_main.py",
    "ambient_calendar_course/docs/INTEGRATIONS.md",
    "ambient_calendar_course/docs/TESTING.md",
    "ambient_calendar_course/docs/WEEKLY_SERIES.md",
    "ambient_calendar_course/docs/evaluation_template.csv",
    "ambient_calendar_course/integrations/openclaw/agent_workspace/AGENTS.md",
    "ambient_calendar_course/integrations/openclaw/client.ts",
    "ambient_calendar_course/integrations/openclaw/index.ts",
    "ambient_calendar_course/integrations/openclaw/openclaw.dedicated.example.json",
    "ambient_calendar_course/integrations/openclaw/openclaw.plugin.json",
    "ambient_calendar_course/integrations/openclaw/package-lock.json",
    "ambient_calendar_course/integrations/openclaw/package.json",
    "ambient_calendar_course/pyproject.toml",
    "ambient_calendar_course/scripts/google_authorize.py",
    "ambient_calendar_course/scripts/led_notify.py",
    "ambient_calendar_course/tests/test_api.py",
    "ambient_calendar_course/tests/test_audio.py",
    "ambient_calendar_course/tests/test_base_follow.py",
    "ambient_calendar_course/tests/test_browser_audio.cjs",
    "ambient_calendar_course/tests/test_browser_audio.py",
    "ambient_calendar_course/tests/test_companion.py",
    "ambient_calendar_course/tests/test_config.py",
    "ambient_calendar_course/tests/test_conversation.py",
    "ambient_calendar_course/tests/test_core.py",
    "ambient_calendar_course/tests/test_deepseek.py",
    "ambient_calendar_course/tests/test_deepseek_motion.py",
    "ambient_calendar_course/tests/test_finder.cjs",
    "ambient_calendar_course/tests/test_frontend.cjs",
    "ambient_calendar_course/tests/test_integrations.py",
    "ambient_calendar_course/tests/test_openclaw.py",
    "ambient_calendar_course/tests/test_quick_event.py",
    "ambient_calendar_course/tests/test_series.py",
    "ambient_calendar_course/tests/test_share_finder.cjs",
    "ambient_calendar_course/tests/test_usb_speaker.py",
    "ambient_calendar_course/tests/test_viewfinder.py",
    "ambient_calendar_course/tests/test_voice_intent.py",
    "ambient_calendar_course/tests/test_web_node.cjs",
    "ambient_calendar_course/tests/test_web_node.py",
    "ambient_calendar_course/tests/test_web_node_runtime.cjs",
    "ambient_calendar_course/tests/test_weekly_plugin.cjs",
    "ambient_calendar_course/tests/test_weekly_semantics.py",
    "deploy/board.env.example",
    "deploy/meridian-calendar.service",
    "deploy/meridian-gateway.service",
    "deploy/meridian-ollama-tunnel.service",
    "deploy/meridian-web-node.service",
    "deploy/meridian-whisper.service",
    "deploy/web-node.env.example",
    "docs/DEPLOYMENT.md",
    "environment.yml",
    "requirements.lock.txt",
    "scripts/check.sh",
    "scripts/common.sh",
    "scripts/fetch-face-model.py",
    "scripts/run-web-node.sh",
    "scripts/run.sh",
    "scripts/setup.sh",
)


def portable_metadata(info):
    info.uid, info.gid = 0, 0
    info.uname, info.gname = "", ""
    info.mode = 0o755 if info.mode & 0o111 else 0o644
    info.mtime = 0
    return info


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--web-node", action="store_true", help="Name the archive for the independent Web Node entrypoint")
    args = parser.parse_args()
    with (ROOT / APP / "pyproject.toml").open("rb") as source:
        version = tomllib.load(source)["project"]["version"]
    name = f"Meridian-{'Web-Node' if args.web_node else 'Node'}-{version}-jetson"
    paths = set()
    for optional in ("LICENSE", "LICENSE.md", "LICENSE.txt"):
        if (ROOT / optional).is_file():
            paths.add(ROOT / optional)
    for pattern in PACKAGE_FILES:
        matches = set(ROOT.glob(pattern))
        if not matches:
            raise FileNotFoundError(pattern)
        paths.update(matches)
    for path in paths:
        if not path.is_file() or path != path.resolve():
            raise ValueError(f"Expected a regular workspace file: {path.relative_to(ROOT)}")

    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    archive_path = output / f"{name}.tar.gz"
    with tempfile.NamedTemporaryFile(dir=output, delete=False) as staging:
        temporary = Path(staging.name)
        try:
            with gzip.GzipFile(fileobj=staging, mode="wb", mtime=0, filename="") as compressed:
                with tarfile.open(fileobj=compressed, mode="w") as archive:
                    for path in sorted(paths):
                        relative = path.relative_to(ROOT).as_posix()
                        archive.add(path, arcname=f"{name}/{relative}",
                                    recursive=False, filter=portable_metadata)
            staging.close()
            temporary.chmod(0o644)
            temporary.replace(archive_path)
        finally:
            temporary.unlink(missing_ok=True)
    print(archive_path)


if __name__ == "__main__":
    main()
