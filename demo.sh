#!/usr/bin/env bash
set -euo pipefail

OUT_DIR="${1:-demo-out}"
python3 room_runtime.py demo --out "$OUT_DIR"
echo "Inspect $OUT_DIR/index.html"
