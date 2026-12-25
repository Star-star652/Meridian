#!/usr/bin/env python3
"""Explicitly restore the optional model after reviewing the vendor notices."""
import argparse
import hashlib
from pathlib import Path
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "ambient_calendar_course/ambient_calendar/static/web-node/vendor/mediapipe-1.5.0/blaze_face_short_range.tflite"
URL = "https://storage.googleapis.com/mediapipe-models/face_detector/blaze_face_short_range/float16/1/blaze_face_short_range.tflite"
SHA = "b4578f35940bf5a1a655214a1cce5cab13eba73c1297cd78e1a04c2380b0152f"

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-file", type=Path, help="path to an existing official file")
    source.add_argument("--download", action="store_true", help="download the designated Google AI Edge model")
    args = parser.parse_args()
    if DEST.is_symlink() or not DEST.resolve().is_relative_to(ROOT):
        raise SystemExit("Unexpected path")
    if DEST.exists():
        if hashlib.sha256(DEST.read_bytes()).hexdigest() == SHA:
            print("Already installed")
            return
        raise SystemExit("Unknown existing file. Refusing to replace it.")
    if args.from_file:
        data = args.from_file.read_bytes()
    else:
        with urllib.request.urlopen(URL, timeout=25) as response:
            if not response.geturl().startswith("https://"):
                raise SystemExit("Expected HTTPS")
            data = response.read(2_000_000)
    if hashlib.sha256(data).hexdigest() != SHA:
        raise SystemExit("Unexpected model hash. No file installed.")
    with tempfile.TemporaryDirectory(dir=DEST.parent) as d:
        stage = Path(d) / "model"
        stage.write_bytes(data)
        DEST.hardlink_to(stage)
    print(DEST)

if __name__ == "__main__":
    main()
