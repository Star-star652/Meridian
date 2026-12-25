#!/usr/bin/env python3
"""Blink a reSpeaker XVF3800 through its official native xvf_host executable.

No arbitrary command from speech is accepted. The user configures this hook.
Native CLI (not xvf_host.py):
https://github.com/respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY/blob/master/host_control/README.md
This adapter is not hardware-verified in the authoring environment.
"""
import argparse
from pathlib import Path
import subprocess
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--xvf-host", required=True, type=Path)
    parser.add_argument("--seconds", type=float, default=1.2)
    parser.add_argument("--color", default="0x00b5a5")
    args = parser.parse_args()
    if not 0.1 <= args.seconds <= 3:
        parser.error("--seconds must be between 0.1 and 3")
    color = int(args.color, 0)
    if not 0 <= color <= 0xFFFFFF:
        parser.error("--color must be a 24-bit RGB integer")
    binary = str(args.xvf_host.expanduser().resolve(strict=True))

    def run(command, value):
        subprocess.run([binary, command, str(value)], check=True, timeout=2)

    try:
        run("led_color", hex(color))
        run("led_effect", 3)
        time.sleep(args.seconds)
    finally:
        run("led_effect", 0)


if __name__ == "__main__":
    main()
