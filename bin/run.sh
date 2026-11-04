#!/bin/zsh
# Entry point for the background services (launchd). WATCHLIST_MODE=serve runs the web app; anything else runs
# the weekly check. WATCHLIST_ARGS adds flags to the check, e.g. "--dry-run --limit 1".
set -u
DIR="${0:A:h:h}"
export PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
PY="${WATCHLIST_PYTHON:-/usr/bin/python3}"
cd "$DIR"
case "${WATCHLIST_MODE:-update}" in
  serve|server) exec "$PY" -m watchlist serve ;;
  *)            exec "$PY" -m watchlist update ${=WATCHLIST_ARGS:-} ;;
esac
