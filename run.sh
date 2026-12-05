#!/bin/bash
# Instrument-ify Core Launcher
PROJECT_DIR="$HOME/src/instrumentify"
cd "$PROJECT_DIR" || exit 1

PORT="${PORT:-8585}"

# Check if already running on port $PORT
if nc -z 127.0.0.1 "$PORT" 2>/dev/null; then
  echo "======================================================================"
  echo "  🎸 Instrument-ify is ALREADY RUNNING on port $PORT!"
  echo "======================================================================"
  echo " • Local URL:           http://localhost:$PORT"
  TS_HOST=$(tailscale status --json 2>/dev/null | grep -o '"DNSName": "[^"]*' | cut -d'"' -f4 | sed 's/\.$//')
  if [ -n "$TS_HOST" ]; then
    echo " • Tailscale HTTPS URL: https://${TS_HOST}/"
  fi
  TS_IP=$(tailscale ip -4 2>/dev/null | head -n1)
  if [ -n "$TS_IP" ]; then
    echo " • Direct Tailscale IP: http://${TS_IP}:$PORT"
  fi
  echo "----------------------------------------------------------------------"
  echo "To stop/restart: lsof -ti:$PORT | xargs kill -9"
  echo "======================================================================"
  exit 0
fi

# Activate Python environment
source "$PROJECT_DIR/venv/bin/activate"

# Launch-time portfolio stats sync (prints its check + outcome in this window)
if [ -x "$PROJECT_DIR/scripts/sync-portfolio-stats.sh" ]; then
  "$PROJECT_DIR/scripts/sync-portfolio-stats.sh" &
fi

# Launch service
PORT="$PORT" python launch.py
