#!/bin/sh
set -eu
cd "$(dirname "$0")"
uv sync --frozen
exec .venv/bin/python console/server.py
