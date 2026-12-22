"""Lightweight shared constants and logging helpers with no heavy ML/LiveKit imports."""
import json
import os
import re
import time

LANGUAGES = {"english": "en-IN", "tamil": "ta-IN"}

LOG_FILE = os.getenv("CALL_LOG", "calls.jsonl")
LATENCY_FILE = os.getenv("LATENCY_LOG", "latency.jsonl")
EMERGENCY_NUMBER = os.getenv("EMERGENCY_NUMBER", "112")
# English only: add the phrases your callers really use, in every language.
EMERGENCY = re.compile(
    r"chest pain|can'?t breathe|cannot breathe|(trouble|difficulty) breathing|"
    r"unconscious|not breathing|heavy bleeding|bleeding heavily|stroke|seizure",
    re.I,
)


def log_event(call_id: str, event: str) -> None:
    _append(LOG_FILE, {"call": call_id, "event": event, "ts": time.time()})


def log_latency(call_id: str, stages: dict) -> None:
    """One line per spoken reply, kept apart from call events so the web page is unaffected."""
    _append(LATENCY_FILE, {"call": call_id, "ts": time.time(), **stages})


def _append(path: str, row: dict) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(row) + "\n")
