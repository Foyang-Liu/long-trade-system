#!/bin/bash
# Runs the daily service and the AI agents on a Mac, in the background. Use: deploy/mac.sh check | start | stop
set -euo pipefail

SERVICE=com.long-trade-system.quant
AGENTS=com.long-trade-system.agents
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
FOLDER="$HOME/Library/LaunchAgents"
DOMAIN="gui/$(id -u)"

is_loaded() { launchctl print "$DOMAIN/$1" >/dev/null 2>&1; }

has_agents() { grep -Eqs '^ *ANTHROPIC_API_KEY *= *[^ ]' "$PROJECT/.env.agents"; }

load() {
  sed "s|PROJECT|$PROJECT|g" "$PROJECT/deploy/$1.plist" > "$FOLDER/$1.plist"
  launchctl bootstrap "$DOMAIN" "$FOLDER/$1.plist"
}

unload() {
  is_loaded "$1" || return 0
  launchctl bootout "$DOMAIN/$1" || true  # It can report an error while the program is still finishing.
  for _ in $(seq 70); do
    is_loaded "$1" || return 0
    sleep 1
  done
  echo "$1 does not stop. Try again in a minute." >&2
  exit 1
}

unload_all() {
  unload "$AGENTS"  # First, so that it can still tell the service that it stops.
  unload "$SERVICE"
}

state() {
  if is_loaded "$1"; then echo "in the background"; else echo "not in the background. Start it with: deploy/mac.sh start"; fi
}

check() {
  echo "Memory: $(($(sysctl -n hw.memsize) / 1073741824)) GB. The full history needs about 5.4 GB free during a scan."
  echo "Disk: $(df -g "$PROJECT" | awk 'NR == 2 {print $4}') GB free. The full history needs about 60 GB, most of it for 30 nightly backups."
  if [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = 1 ] && [ -x "$PROJECT/.venv/bin/python" ] &&
     [ "$("$PROJECT/.venv/bin/python" -c 'import platform; print(platform.machine())')" = x86_64 ]; then
    echo "Python: made for Intel Macs, so it runs slower here. To replace it: uv sync --python cpython-3.13-macos-aarch64"
  fi
  echo "Service: $(state "$SERVICE")"
  if has_agents; then echo "AI agents: $(state "$AGENTS")"; else echo "AI agents: not set up. See the README"; fi
}

start() {
  case "$PROJECT" in *[\&\|\<\>\\]*) echo "The folder's path may not contain & | < > or \\" >&2; exit 1 ;; esac
  [ -x "$PROJECT/.venv/bin/quant" ] && [ -x "$PROJECT/.venv/bin/agents" ] ||
    { echo "First run this in the project folder: uv sync" >&2; exit 1; }
  unload_all
  mkdir -p "$FOLDER" "$PROJECT/data"
  load "$SERVICE"
  if has_agents; then
    load "$AGENTS"
    echo "Started the service and the AI agents. They also start by themselves when you log in."
  else
    rm -f "$FOLDER/$AGENTS.plist"
    echo "Started the service. It also starts by itself when you log in."
    echo "The AI agents are not set up, so signals come without a review. See the README."
  fi
  echo "Status page: http://localhost:8321/status. Logs: data/service.log and data/agents.log"
}

stop() {
  unload_all
  rm -f "$FOLDER/$SERVICE.plist" "$FOLDER/$AGENTS.plist"
  echo "Stopped. It does not start again by itself. Your data is still there."
}

case "${1:-}" in
  check | start | stop) "$1" ;;
  *) echo "Use: deploy/mac.sh check | start | stop" >&2; exit 2 ;;
esac
