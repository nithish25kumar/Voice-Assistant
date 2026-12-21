"""Emergency escalation, warm handoff and call logging for a LiveKit receptionist.

Use:  class ClinicReceptionist(SafetyHandoffAgent): ...
      pass your own instructions to super().__init__(instructions=...)
Env:  SIP_OUTBOUND_TRUNK_ID, STAFF_PHONE_NUMBER, EMERGENCY_NUMBER (default 112)
Dashboard:  python receptionist_features.py
"""
import json, os, re, time
from collections import Counter

from livekit.agents import Agent, RunContext, StopResponse, function_tool
from livekit.agents.beta.workflows import WarmTransferTask

LOG_FILE = os.getenv("CALL_LOG", "calls.jsonl")
EMERGENCY_NUMBER = os.getenv("EMERGENCY_NUMBER", "112")
# English only: add the phrases your callers really use, in every language.
EMERGENCY = re.compile(
    r"chest pain|can'?t breathe|cannot breathe|(trouble|difficulty) breathing|"
    r"unconscious|not breathing|heavy bleeding|bleeding heavily|stroke|seizure", re.I)


def log_event(call_id: str, event: str) -> None:
    parent = os.path.dirname(LOG_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(LOG_FILE, "a") as f:
        f.write(json.dumps({"call": call_id, "event": event, "ts": time.time()}) + "\n")


class SafetyHandoffAgent(Agent):
    call_id = "unknown"  # set this to ctx.room.name in your entrypoint

    async def on_user_turn_completed(self, turn_ctx, new_message):
        # Fixed rule, so an emergency does not depend on the LLM choosing a tool.
        if EMERGENCY.search(new_message.text_content or ""):
            log_event(self.call_id, "emergency")
            await self.session.say(
                f"This may be an emergency. Please hang up and call {EMERGENCY_NUMBER} "
                "now, or go to the nearest emergency department.",
                allow_interruptions=False)
            raise StopResponse()

    @function_tool()
    async def transfer_to_staff(self, context: RunContext, reason: str) -> str:
        """Transfer the caller to clinic staff. Use when the caller asks for a person
        or you cannot help.

        Args:
            reason: Short summary of why the caller needs a person.
        """
        log_event(self.call_id, "handoff_requested")
        try:
            await WarmTransferTask(
                sip_call_to=os.environ["STAFF_PHONE_NUMBER"],
                sip_trunk_id=os.environ["SIP_OUTBOUND_TRUNK_ID"],
                chat_ctx=self.chat_ctx,
                extra_instructions=f"Reason for transfer: {reason}",
            )
        except Exception:
            log_event(self.call_id, "handoff_failed")
            return "Staff could not be reached. Apologise and ask them to call again later."
        log_event(self.call_id, "handoff_done")
        self.session.shutdown()
        return "Transferred."


def dashboard() -> None:
    if not os.path.exists(LOG_FILE):
        print("No events logged yet.")
        return
    with open(LOG_FILE) as f:
        rows = [json.loads(line) for line in f if line.strip()]
    print("Calls:", len({r["call"] for r in rows}))
    for event, n in Counter(r["event"] for r in rows).most_common():
        print(f"{event}: {n}")


if __name__ == "__main__":
    dashboard()