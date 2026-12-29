#!/bin/bash
# Runs the daily service on a Mac, in the background. Use: deploy/mac.sh check | start | stop
set -euo pipefail

LABEL=com.long-trade-system.quant
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
AGENT="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

is_loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

unload() {
  is_loaded || return 0
  launchctl bootout "$DOMAIN/$LABEL" || true  # It can report an error while the service is still finishing.
  for _ in $(seq 70); do
    is_loaded || return 0
    sleep 1
  done
  echo "The service does not stop. Try again in a minute." >&2
  exit 1
}

check() {
  echo "Memory: $(($(sysctl -n hw.memsize) / 1073741824)) GB. The full history needs about 5.4 GB free during a scan."
  echo "Disk: $(df -g "$PROJECT" | awk 'NR == 2 {print $4}') GB free. The full history needs about 60 GB, most of it for 30 nightly backups."
  if [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = 1 ] && [ -x "$PROJECT/.venv/bin/python" ] &&
     [ "$("$PROJECT/.venv/bin/python" -c 'import platform; print(platform.machine())')" = x86_64 ]; then
    echo "Python: made for Intel Macs, so it runs slower here. To replace it: uv sync --python cpython-3.13-macos-aarch64"
  fi
  if is_loaded; then echo "Service: in the background"; else echo "Service: not in the background. Start it with: deploy/mac.sh start"; fi
}

start() {
  case "$PROJECT" in *[\&\|\<\>\\]*) echo "The folder's path may not contain & | < > or \\" >&2; exit 1 ;; esac
  [ -x "$PROJECT/.venv/bin/quant" ] || { echo "First run this in the project folder: uv sync" >&2; exit 1; }
  unload
  mkdir -p "$HOME/Library/LaunchAgents" "$PROJECT/data"
  sed "s|PROJECT|$PROJECT|g" "$PROJECT/deploy/$LABEL.plist" > "$AGENT"
  launchctl bootstrap "$DOMAIN" "$AGENT"
  echo "Started. It also starts by itself when you log in."
  echo "Status page: http://localhost:8321/status. Log: data/service.log"
}

stop() {
  unload
  rm -f "$AGENT"
  echo "Stopped. It does not start again by itself. Your data is still there."
}

case "${1:-}" in
  check | start | stop) "$1" ;;
  *) echo "Use: deploy/mac.sh check | start | stop" >&2; exit 2 ;;
esac
