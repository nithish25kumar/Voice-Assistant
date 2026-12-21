#!/usr/bin/env bash
set -euo pipefail

AGENT_PID=""
WEB_PID=""

cleanup() {
  if [[ -n "${AGENT_PID}" ]] && kill -0 "${AGENT_PID}" 2>/dev/null; then
    kill -TERM "${AGENT_PID}" 2>/dev/null || true
  fi
  if [[ -n "${WEB_PID}" ]] && kill -0 "${WEB_PID}" 2>/dev/null; then
    kill -TERM "${WEB_PID}" 2>/dev/null || true
  fi
  wait 2>/dev/null || true
}

trap cleanup SIGINT SIGTERM EXIT

export DB_PATH="${DB_PATH:-/app/clinic.db}"
export CALL_LOG="${CALL_LOG:-/app/calls.jsonl}"
export WEB_HOST="${WEB_HOST:-0.0.0.0}"
export PORT="${PORT:-${WEB_PORT:-8080}}"

if [[ "${RUN_AGENT:-1}" != "0" ]] && [[ -n "${LIVEKIT_URL:-}" ]] && [[ -n "${LIVEKIT_API_KEY:-}" ]] && [[ -n "${LIVEKIT_API_SECRET:-}" ]]; then
  echo "Starting LiveKit voice agent..."
  python agent.py start &
  AGENT_PID=$!
else
  echo "Skipping LiveKit voice agent (RUN_AGENT=0 or LiveKit env vars missing)."
fi

echo "Starting web server on ${WEB_HOST}:${PORT}..."
python web_server.py &
WEB_PID=$!

# Keep running while the web server is alive; stop both on container shutdown.
wait "${WEB_PID}"
