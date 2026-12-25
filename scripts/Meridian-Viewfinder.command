#!/bin/zsh
set -eu
cd "$(dirname "$0")/.."
exec .conda-env/bin/python -B scripts/open-viewfinder.py
