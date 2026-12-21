"""Lightweight shared constants and logging helpers with no heavy ML/LiveKit imports."""
import json
import os
import re
import time

LANGUAGES = {"english": "en-IN", "tamil": "ta-IN"}

LOG_FILE = os.getenv("CALL_LOG", "calls.jsonl")
EMERGENCY_NUMBER = os.getenv("EMERGENCY_NUMBER", "112")
# English only: add the phrases your callers really use, in every language.
EMERGENCY = re.compile(
    r"chest pain|can'?t breathe|cannot breathe|(trouble|difficulty) breathing|"
    r"unconscious|not breathing|heavy bleeding|bleeding heavily|stroke|seizure",
    re.I,
)


def log_event(call_id: str, event: str) -> None:
    parent = os.path.dirname(LOG_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(LOG_FILE, "a") as f:
        f.write(json.dumps({"call": call_id, "event": event, "ts": time.time()}) + "\n")
