#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
exec .conda-env/bin/python -B scripts/preview-companion.py
