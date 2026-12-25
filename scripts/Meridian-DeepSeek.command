#!/bin/bash
set -eu
cd "$(dirname "$0")/../ambient_calendar_course"
exec ../.conda-env/bin/python -B -m ambient_calendar.deepseek_link
