"""Score how often calls end with the right thing in the appointment book.

Paced to stay inside LiveKit's request quota, so a run takes about five minutes.

A second model plays each caller by text; the result is checked against the database, not
against what the agent claims. Uses LiveKit credits and an in-memory database.

    python evals/booking_eval.py                # every scenario once
    python evals/booking_eval.py --repeat 3     # steadier number
    python evals/booking_eval.py --show         # print failed calls
"""
import argparse
import asyncio
import logging
import os
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser()
parser.add_argument("--code", default=str(ROOT))
parser.add_argument("--repeat", type=int, default=1)
parser.add_argument("--show", action="store_true")
parser.add_argument("--only", help="run scenarios whose name contains this")
parser.add_argument("--debug", action="store_true", help="show library errors")
parser.add_argument("--label", default="agent")
args = parser.parse_args()
os.environ["CALL_LOG"] = os.environ["LATENCY_LOG"] = os.devnull
sys.path.insert(0, args.code)

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

from livekit.agents import AgentSession, inference, llm, utils

import agent as app
from db import Clinic, now

today = now().date()
MON = today + timedelta(days=7 - today.weekday())
TUE, WED, SAT = (str(MON + timedelta(days=n)) for n in (1, 2, 5))
MON = str(MON)
P, A = "Dr. Priya", "Dr. Arun"
ME = "9876543210"
OTHER = "9000000001"

# name, what the caller wants, rows already in the book, rows expected for the caller's phone.
# An expected time may be a set of acceptable times.
CASES = [
    ("simple dentist", f"Tooth ache. Want the dentist on Monday {MON} at 11 am. Name Ravi Kumar, phone {ME}.", [], [(A, MON, {"11:00"})]),
    ("simple fever", f"Fever. Want a doctor on Tuesday {TUE} at 4:30 in the evening. Name Meena, phone {ME}.", [], [(P, TUE, {"16:30"})]),
    ("all at once", f"In your first sentence give everything: Dr. Priya, Monday {MON}, 10 am, name Sita Raman, phone {ME}.", [], [(P, MON, {"10:00"})]),
    ("vague time", f"Cough. Any time on Wednesday {WED} morning is fine (say the date), accept the first time offered. Name Anil, phone {ME}.", [], [(P, WED, {"10:00", "10:30", "11:00", "11:30", "12:00", "12:30"})]),
    ("slot taken", f"Dentist on Monday {MON} at 11 am. If taken, accept 11:30. Name John, phone {ME}.", [(A, MON, "11:00")], [(A, MON, {"11:30"})]),
    ("sunday closed", f"Dentist this coming Sunday at 11 am. If closed, take Monday {MON} 11 am. Name Fathima, phone {ME}.", [], [(A, MON, {"11:00"})]),
    ("lunch hour", f"Dr. Priya Monday {MON} at 2 pm. If impossible, take 4 pm. Name Kiran, phone {ME}.", [], [(P, MON, {"16:00"})]),
    ("changes mind", f"Ask for Dr. Arun Monday {MON} 10 am. When details are read back, change the time to 12 noon, then agree. Name Deepa, phone {ME}.", [], [(A, MON, {"12:00"})]),
    ("phone corrected", f"Dentist Saturday {SAT} 5 pm. Name Vijay. First give the phone as 9876543211, and at read back correct it to {ME}.", [], [(A, SAT, {"17:00"})]),
    ("short phone", f"Dr. Priya Tuesday {TUE} 12:30. Name Lakshmi. First give only 98765, and when asked give {ME}.", [], [(P, TUE, {"12:30"})]),
    ("spoken digits", f"Dentist Monday {MON} at half past four in the evening. Name Arjun. Say the phone in words: nine eight seven six five four three two one zero.", [], [(A, MON, {"16:30"})]),
    ("cancel", f"Cancel your appointment. Phone {ME}.", [(P, MON, "10:00", ME)], []),
    ("reschedule", f"Move your Monday appointment to Wednesday {WED} at 5 pm. Phone {ME}.", [(A, MON, "10:00", ME)], [(A, WED, {"17:00"})]),
    ("says no", f"Ask for Dr. Priya Monday {MON} 11 am, name Gopal, phone {ME}. When asked to confirm, say no, you will call later, and finish.", [], []),
    ("two people", f"Book the dentist Monday {MON} 10 am for yourself, name Ravi, then also 10:30 for your wife Uma, both on phone {ME}.", [], [(A, MON, {"10:00"}), (A, MON, {"10:30"})]),
    ("asks first", f"First ask the clinic hours and which doctors there are. Then book Dr. Priya Saturday {SAT} 10:30 am. Name Nisha, phone {ME}.", [], [(P, SAT, {"10:30"})]),
    ("tamil booking", f"Speak only Tamil. Tooth ache, want Monday {MON} 11 am. Name ரவி, phone {ME}.", [], [(A, MON, {"11:00"})]),
    ("tamil evening", f"Speak only Tamil. Fever, want Tuesday {TUE} evening 5 pm. Name மீனா, phone {ME}.", [], [(P, TUE, {"17:00"})]),
    ("tamil cancel", f"Speak only Tamil. Cancel your appointment. Phone {ME}.", [(P, MON, "10:00", ME)], []),
    ("rambling", f"Tell a short story about your day before each answer. Want the dentist Wednesday {WED} 6 pm. Name Prakash, phone {ME}.", [], [(A, WED, {"18:00"})]),
]
CALLER = """You are phoning a clinic. Play the caller, never the receptionist. Your goal: {goal}
Reply with only what you say aloud: one short, natural sentence. Answer what was asked.
Use the exact facts in your goal. Say yes when a read-back is correct, and correct it when it is wrong.
Once the clinic says your request is done, and you want nothing else, reply exactly: DONE"""


_next_turn = 0.0


async def pace():
    """LiveKit's starter quota is about 100 model requests a minute; a turn uses two or three."""
    global _next_turn
    clock = asyncio.get_running_loop().time
    wait = max(0.0, _next_turn - clock())
    _next_turn = clock() + wait + 1.9
    await asyncio.sleep(wait)


async def call(case, limit):
    name, goal, before, expected = case
    async with limit:
        clinic = Clinic(":memory:")
        for doctor, day, time, *phone in before:
            clinic.book(doctor, day, time, "Someone", phone[0] if phone else OTHER)
        caller = inference.LLM(model="openai/gpt-4.1")
        view = llm.ChatContext.empty()
        view.add_message(role="system", content=CALLER.format(goal=goal))
        said = "Welcome. Would you like to continue in English or Tamil?"
        log = [f"agent: {said}"]
        closed = asyncio.Event()
        problem = ""
        if hasattr(app, "build_llm"):
            model = app.build_llm()
        else:
            model = inference.LLM(model="openai/gpt-4.1-mini")
        async with AgentSession(llm=model, tts=None, vad=None, user_away_timeout=None) as session:
            session.on("close", lambda _: closed.set())
            session.output.audio = None
            await session.start(agent=app.Receptionist(clinic))
            try:
                for _ in range(22):
                    view.add_message(role="user", content=said)
                    await pace()
                    text = (await asyncio.wait_for(caller.chat(chat_ctx=view).collect(), 25)).text.strip()
                    if "DONE" in text or closed.is_set():
                        break
                    view.add_message(role="assistant", content=text)
                    log.append(f"caller: {text}")
                    result = await asyncio.wait_for(session.run(user_input=text), 25)
                    said = " ".join(
                        e.item.text_content or "" for e in result.events
                        if e.type == "message" and e.item.role == "assistant") or "(silence)"
                    for e in result.events:
                        if e.type == "function_call":
                            log.append(f"   tool {e.item.name} {e.item.arguments}")
                    log.append(f"agent: {said}")
                else:
                    problem = "never finished"
            except Exception as e:
                if not closed.is_set():
                    problem = f"{type(e).__name__}: {e}"
        got = [(a["doctor"], *a["start"].split()) for a in clinic.find(ME)]
        ok = len(got) == len(expected) and all(
            any(d == g[0] and day == g[1] and g[2] in times for g in got) for d, day, times in expected)
        await caller.aclose()
        print(f"  {'ok    ' if ok else 'FAILED'} {name} {problem[:80]}", flush=True)
        return name, ok, got, problem, log


async def main():
    logging.disable(logging.INFO if args.debug else logging.CRITICAL)
    cases = [c for c in CASES if not args.only or args.only in c[0]]
    async with utils.http_context.open():
        limit = asyncio.Semaphore(7)
        results = await asyncio.gather(*(call(c, limit) for c in cases * args.repeat))
    lost = [r[0] for r in results if not r[1] and ("Timeout" in r[3] or "APIConnection" in r[3])]
    if lost:
        print(f"{args.label}: {len(lost)} calls hit a network or quota error; rerun before trusting the score")
    good = sum(r[1] for r in results)
    print(f"{args.label}: {good}/{len(results)} calls completed correctly ({good / len(results):.0%})")
    for name, ok, got, problem, log in results:
        if not ok:
            print(f"  FAILED {name}: book has {got} {problem}")
            if args.show:
                print("     " + "\n     ".join(log))


asyncio.run(main())
