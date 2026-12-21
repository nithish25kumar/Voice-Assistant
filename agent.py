import math
import os
from dotenv import load_dotenv
from livekit import agents
from livekit.agents import AgentServer, AgentSession, JobExecutorType, RunContext, function_tool, inference
from livekit.agents.worker import ServerEnvOption
from livekit.agents.llm import ToolError
from livekit.plugins import silero

load_dotenv()  # must run before the local imports, which read environment variables

from db import DOCTORS, Clinic, now
from language_features import LanguageMixin, sarvam_speech
from receptionist_features import EMERGENCY_NUMBER, SafetyHandoffAgent, log_event


def instructions():
    doctors = ", ".join(f"{n} ({s})" for n, s in DOCTORS.items())
    return f"""You are the phone receptionist of a small clinic. Speak short, plain sentences,
one question at a time, with no lists, symbols or markdown.
Today is {now():%A, %Y-%m-%d %H:%M} IST. Doctors: {doctors}.
Hours: Monday to Saturday, 10:00 to 13:00 and 16:00 to 19:00.
You book, reschedule and cancel appointments. Always check free slots before offering a time,
and offer at most three. Before any booking, change or cancellation, read the details back,
including the phone number digit by digit, and wait for a clear yes.
Never say something is done unless the tool succeeded.
Never give medical advice. If the caller describes an emergency such as chest pain,
trouble breathing or heavy bleeding, tell them to call {EMERGENCY_NUMBER} or go to a hospital now.
If the caller asks for a person or you cannot help, use transfer_to_staff.
For a language request, use set_language, not transfer_to_staff.
You cannot arrange callbacks. If a transfer fails, say so and ask them to call again later."""


def safe(fn, *args):
    try:
        return fn(*args)
    except ValueError as e:
        raise ToolError(str(e))


class Receptionist(LanguageMixin, SafetyHandoffAgent):
    def __init__(self, clinic: Clinic):
        super().__init__(instructions=instructions())
        self.clinic = clinic

    @function_tool
    async def free_slots(self, ctx: RunContext, doctor: str, day: str):
        """List free times. doctor is the exact doctor name, day is YYYY-MM-DD."""
        return safe(self.clinic.free_slots, doctor, day) or "No free slots that day."

    @function_tool
    async def book(self, ctx: RunContext, doctor: str, day: str, time: str, name: str, phone: str):
        """Book after the caller confirms. day is YYYY-MM-DD, time is 24-hour HH:MM."""
        appt_id = safe(self.clinic.book, doctor, day, time, name, phone)
        log_event(self.call_id, "booked")
        return f"Booked. Appointment id {appt_id}."

    @function_tool
    async def find_appointments(self, ctx: RunContext, phone: str):
        """Find the caller's upcoming appointments by phone number."""
        return safe(self.clinic.find, phone) or "No upcoming appointments."

    @function_tool
    async def cancel(self, ctx: RunContext, appointment_id: int, phone: str):
        """Cancel an appointment after the caller confirms."""
        safe(self.clinic.cancel, appointment_id, phone)
        return "Cancelled."

    @function_tool
    async def reschedule(self, ctx: RunContext, appointment_id: int, phone: str, day: str, time: str):
        """Move an appointment after the caller confirms. day YYYY-MM-DD, time HH:MM."""
        safe(self.clinic.reschedule, appointment_id, phone, day, time)
        return "Rescheduled."


server = AgentServer(
    job_executor_type=(
        JobExecutorType.THREAD
        if os.getenv("AGENT_EXECUTOR", "thread").lower() == "thread"
        else JobExecutorType.PROCESS
    ),
    num_idle_processes=ServerEnvOption(
        dev_default=0,
        prod_default=int(os.getenv("AGENT_IDLE_PROCESSES", "0")),
    ),
    load_threshold=ServerEnvOption(
        dev_default=math.inf,
        prod_default=float(os.getenv("AGENT_LOAD_THRESHOLD", "0.95")),
    ),
    initialize_process_timeout=float(os.getenv("AGENT_INIT_TIMEOUT", "60")),
)


@server.rtc_session()
async def entrypoint(ctx: agents.JobContext):
    session = AgentSession(
        **sarvam_speech(),
        llm="openai/gpt-4.1-mini",
        vad=silero.VAD.load(),
        turn_handling={"turn_detection": inference.TurnDetector()},
    )
    receptionist = Receptionist(Clinic())
    receptionist.call_id = ctx.room.name
    log_event(receptionist.call_id, "call_started")
    await session.start(room=ctx.room, agent=receptionist)


if __name__ == "__main__":
    agents.cli.run_app(server)