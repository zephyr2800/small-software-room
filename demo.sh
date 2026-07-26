#!/usr/bin/env bash
set -euo pipefail

OUT_DIR="${1:-demo-out}"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python3 "$SCRIPT_DIR/room_runtime.py" demo --out "$OUT_DIR"
echo "Inspect $OUT_DIR/index.html"
