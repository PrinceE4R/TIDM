#!/usr/bin/env bash
set -euo pipefail

# TIDM portable single-entry launcher (macOS / Linux)
# Zero-footprint: uses local ./.venv and process-scoped ./bin PATH only.

TIDM_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TIDM_PY="$TIDM_ROOT/.venv/bin/python"

if [[ ! -x "$TIDM_PY" ]]; then
  echo "[TIDM] Portable environment not found at $TIDM_PY" >&2
  echo "[TIDM] Run: python3 \"$TIDM_ROOT/setup.py\"" >&2
  exit 1
fi

cd "$TIDM_ROOT"

# Inline CLI management flags
case "${1:-}" in
  --uninstall|--uninstall-explorer|--uninstall-browsers|--install-explorer|--install-browser|--verify|--help|-h|--inline|--version)
    exec "$TIDM_PY" -m app.main "$@"
    ;;
esac

# Try forwarding to an already-running TIDM instance via local IPC
if "$TIDM_PY" -m app.main --try-ipc "$@" >/dev/null 2>&1; then
  exit 0
fi

# If already attached to a TTY, run directly
if [[ -t 0 && -t 1 ]]; then
  exec "$TIDM_PY" -m app.main "$@"
fi

# Launch in an available GUI terminal emulator
if [[ "$(uname -s)" == "Darwin" ]]; then
  if command -v open >/dev/null 2>&1 && [[ -d "/Applications/iTerm.app" ]]; then
    open -a iTerm "$TIDM_ROOT"
  fi
  osascript -e "tell application \"Terminal\" to do script \"cd '$TIDM_ROOT' && '$TIDM_PY' -m app.main $(printf '%q ' "$@")\"" >/dev/null
  exit 0
fi

for term in kitty ghostty wezterm gnome-terminal konsole xfce4-terminal xterm; do
  if command -v "$term" >/dev/null 2>&1; then
    case "$term" in
      gnome-terminal) exec "$term" -- "$TIDM_PY" -m app.main "$@" ;;
      konsole|xfce4-terminal|xterm) exec "$term" -e "$TIDM_PY" -m app.main "$@" ;;
      *) exec "$term" "$TIDM_PY" -m app.main "$@" ;;
    esac
  fi
done

exec "$TIDM_PY" -m app.main "$@"
