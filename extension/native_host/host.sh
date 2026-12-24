#!/usr/bin/env bash
set -euo pipefail
HOST_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TIDM_ROOT="$(cd "$HOST_DIR/../.." && pwd)"
exec "$TIDM_ROOT/.venv/bin/python" -u "$HOST_DIR/host.py"
