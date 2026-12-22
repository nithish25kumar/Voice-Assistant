import math
import os
from datetime import timedelta

from dotenv import load_dotenv
from livekit import agents
from livekit.agents import AgentServer, AgentSession, JobExecutorType, RunContext, function_tool, inference, llm
from livekit.agents.worker import ServerEnvOption
from livekit.agents.llm import ToolError
from livekit.plugins import silero

load_dotenv()  # must run before the local imports, which read environment variables

from conversation_features import REPLY_DELAY, SILENCE_SECONDS, ConversationMixin
from db import DOCTORS, TIMES, Clinic, now
from language_features import LanguageMixin, sarvam_speech
from receptionist_features import EMERGENCY_NUMBER, SafetyHandoffAgent, log_event


def availability(clinic):
    """The coming week's slots, so most calls need no lookup before offering a time."""
    lines = []
    for n in range(8):
        d = now().date() + timedelta(days=n)
        name = {0: "today, ", 1: "tomorrow, "}.get(n, "") + f"{d:%A} {d}"
        if d.weekday() == 6:
            lines.append(f"{name}: closed")
            continue
        for doctor in DOCTORS:
            free = clinic.free_slots(doctor, str(d))
            gone = [t for t in TIMES if t not in free]
            state = ("nothing free" if not free else "all slots free" if not gone
                     else f"free {' '.join(free)}" if len(free) < len(gone)
                     else f"all free except {' '.join(gone)}")
            lines.append(f"{name}, {doctor}: {state}")
    return "\n".join(lines)


def instructions(clinic):
    doctors = ", ".join(f"{n} ({s})" for n, s in DOCTORS.items())
    return f"""You are the phone receptionist of a small clinic. Talk like a friendly person on the
phone: one or two short sentences, one question at a time, no lists, symbols or markdown.
Say days and times naturally, like "Monday at eleven in the morning", never as 2026-01-31 or 16:00.
If the appointment is today or tomorrow, say that word when you offer it and when you read it back.
Do not start with "Okay", "Alright" or "Sure"; the caller has already heard that.

Now: {now():%A, %Y-%m-%d %H:%M} IST. Doctors: {doctors}.
Hours: Monday to Saturday, 10:00 to 13:00 and 16:00 to 19:00, slots every half hour: {" ".join(TIMES)}.
Availability when this call began:
{availability(clinic)}
For a later date, or if a booking is refused, use free_slots.

To book you need the doctor, day, time, name and a 10-digit phone number. Work out the doctor from
the problem: teeth or gums is the dentist, anything else the general physician. Take whatever the
caller already said and ask only for the next missing item. If their time is free, accept it;
otherwise offer the two or three nearest free times. If the phone number is not 10 digits, say how
many you heard and ask again.
When you have everything, read it back once in one sentence, with the phone number digit by digit,
and ask if it is right. Call book only after the caller says yes, and call it straight away then.
If they correct something, read back the corrected details and ask again.
To cancel or move an appointment, ask for the phone number, call find_appointments, confirm which one
and any new time, then call the tool after a yes.
Never say something is done unless the tool succeeded. After it succeeds, say so and ask if there is
anything else. When they need nothing more, use end_call without saying goodbye yourself.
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


class Receptionist(ConversationMixin, LanguageMixin, SafetyHandoffAgent):
    def __init__(self, clinic: Clinic):
        super().__init__(instructions=instructions(clinic))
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
        log_event(self.call_id, "cancelled")
        return "Cancelled."

    @function_tool
    async def reschedule(self, ctx: RunContext, appointment_id: int, phone: str, day: str, time: str):
        """Move an appointment after the caller confirms. day YYYY-MM-DD, time HH:MM."""
        safe(self.clinic.reschedule, appointment_id, phone, day, time)
        log_event(self.call_id, "rescheduled")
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


def build_llm():
    """Speed first. The second model takes over if the first is slow or down."""
    return llm.FallbackAdapter(
        [inference.LLM(model=os.getenv("LLM_MODEL", "google/gemini-2.5-flash-lite")),
         inference.LLM(model="openai/gpt-4.1-mini")],
        attempt_timeout=3.0)


def build_session():
    """Tuned for a short gap before each reply; evals/voice_latency.py measures it."""
    return AgentSession(
        **sarvam_speech(),
        llm=build_llm(),
        vad=silero.VAD.load(min_silence_duration=0.25),
        turn_handling={
            "turn_detection": inference.TurnDetector(),
            # max_delay is the wait when the caller sounds unfinished, as between phone digits.
            "endpointing": {"min_delay": REPLY_DELAY, "max_delay": 1.8},
            # Start the reply, voice included, before the turn is confirmed.
            "preemptive_generation": {"preemptive_tts": True},
        },
        user_away_timeout=SILENCE_SECONDS,
    )


@server.rtc_session()
async def entrypoint(ctx: agents.JobContext):
    session = build_session()
    receptionist = Receptionist(Clinic())
    receptionist.call_id = ctx.room.name
    log_event(receptionist.call_id, "call_started")

    @session.on("close")
    def _(_ev):
        if receptionist.ended_by_agent:  # not after a transfer: staff are on the line
            ctx.delete_room()

    await session.start(room=ctx.room, agent=receptionist)


if __name__ == "__main__":
    agents.cli.run_app(server)
