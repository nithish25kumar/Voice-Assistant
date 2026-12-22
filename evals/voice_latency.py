"""Measure the silence a caller hears before each reply, using real speech.

Prints two numbers per reply: "first sound", which is usually a short "Okay.", and "pause
after it", the silence before the actual answer (0 when the answer follows on directly).

Synthesises a caller with Sarvam, plays it into the agent in real time, and times the gap
from the caller's last audible sample to the agent's first audible sample. Uses your
LiveKit and Sarvam credits (a few cents a run) and an in-memory database.

    python evals/voice_latency.py            # one booking call
    python evals/voice_latency.py --tamil    # the same call in Tamil
    python evals/voice_latency.py --lines    # also print what each side said
"""
import argparse
import asyncio
import logging
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser()
parser.add_argument("--code", default=str(ROOT), help="folder holding the agent.py to test")
parser.add_argument("--lines", action="store_true")
parser.add_argument("--tamil", action="store_true")
parser.add_argument("--label", default="agent")
args = parser.parse_args()
os.environ.setdefault("CALL_LOG", os.devnull)
os.environ.setdefault("LATENCY_LOG", os.devnull)
sys.path.insert(0, args.code)

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

import numpy as np
from livekit import rtc
from livekit.agents import AgentSession, inference, utils
from livekit.agents.voice import io
from livekit.plugins import sarvam, silero

import agent as app
from db import Clinic

RATE = 16000
STEP = RATE // 50  # 20 ms
AUDIBLE = 300  # int16 amplitude
CALLER = [
    "English please.",
    "I have a tooth ache, I need to see the dentist.",
    "Monday morning, around eleven if possible.",
    "My name is Ravi Kumar.",
    "My number is nine eight seven six five, four three two one zero.",
    "Yes, that is correct, please book it.",
    "No, that's all, thank you.",
]
TAMIL = [
    "தமிழ்.",
    "எனக்கு பல் வலி, டாக்டரைப் பார்க்கணும்.",
    "திங்கட்கிழமை காலை பதினோரு மணிக்கு.",
    "என் பேர் ரவி குமார்.",
    "என் நம்பர் ஒன்பது எட்டு ஏழு ஆறு ஐந்து, நாலு மூணு ரெண்டு ஒண்ணு பூஜ்யம்.",
    "ஆமா, சரி, புக் பண்ணுங்க.",
    "வேற எதுவும் இல்லை, நன்றி.",
]


class Mic(io.AudioInput):
    """Real-time microphone: silence, or the queued caller line."""

    def __init__(self):
        super().__init__(label="caller")
        self.pcm = np.zeros(0, np.int16)
        self.last_voice = 0.0
        self.next_at = None

    async def __anext__(self):
        now = time.perf_counter()
        self.next_at = now if self.next_at is None else self.next_at + 0.02
        await asyncio.sleep(max(0, self.next_at - now))
        chunk, self.pcm = self.pcm[:STEP], self.pcm[STEP:]
        if len(chunk) < STEP:
            chunk = np.pad(chunk, (0, STEP - len(chunk)))
        if np.abs(chunk).max() > AUDIBLE:
            self.last_voice = time.perf_counter()
        return rtc.AudioFrame(chunk.tobytes(), RATE, 1, STEP)


class Speaker(io.AudioOutput):
    """Pretends to play audio, and notes when the first audible sample would be heard."""

    def __init__(self):
        super().__init__(label="speaker", capabilities=io.AudioOutputCapabilities(pause=False))
        self.start, self.length, self.heard, self.timer = None, 0.0, None, None
        self.answer, self.dry_at = None, 0.0
        self.first_heard = asyncio.Event()
        self.pauses = []
        self.onsets = []  # when each separate utterance became audible

    async def capture_frame(self, frame):
        await super().capture_frame(frame)
        if self.start is None:
            self.start = time.perf_counter()
            self.heard = self.answer = None
            self.on_playback_started(created_at=time.time())
        if self.heard is None:
            loud = np.flatnonzero(np.abs(np.frombuffer(frame.data, np.int16)) > AUDIBLE)
            if len(loud):
                self.heard = max(time.perf_counter(), self.start + self.length) + loud[0] / frame.sample_rate
                self.onsets.append(self.heard)
                self.first_heard.set()
        # A gap of near silence inside one reply separates the "Okay." from the answer.
        pcm = np.abs(np.frombuffer(frame.data, np.int16))
        now = max(time.perf_counter(), self.start + self.length)
        self.length = now - self.start  # playback stalls if audio arrives late
        if self.heard is not None and self.answer is None and now >= self.dry_at + 0.06:
            loud = np.flatnonzero(pcm > AUDIBLE)
            if len(loud):
                self.answer = now + loud[0] / frame.sample_rate
                self.pauses.append(self.answer - self.dry_at)
        if (pcm > AUDIBLE).any():
            self.dry_at = now + frame.duration
        self.length += frame.duration

    def _finish(self, interrupted):
        if self.start is None:
            return
        played = min(self.length, time.perf_counter() - self.start) if interrupted else self.length
        if self.timer:
            self.timer.cancel()
        self.start, self.length, self.timer = None, 0.0, None
        self.on_playback_finished(playback_position=played, interrupted=interrupted)

    def flush(self):
        super().flush()
        if self.start is not None:
            wait = max(0, self.start + self.length - time.perf_counter())
            self.timer = asyncio.get_running_loop().call_later(wait, self._finish, False)

    def clear_buffer(self):
        self._finish(True)


async def synth(tts, text):
    stream = tts.synthesize(text)
    pcm = np.concatenate([np.frombuffer(e.frame.data, np.int16) async for e in stream])
    loud = np.flatnonzero(np.abs(pcm) > AUDIBLE)
    return pcm[: loud[-1] + 1]


def make_session():
    if hasattr(app, "build_session"):
        return app.build_session()
    return AgentSession(  # the setup agent.py had before build_session existed
        **app.sarvam_speech(), llm="openai/gpt-4.1-mini", vad=silero.VAD.load(),
        turn_handling={"turn_detection": inference.TurnDetector()})


async def main():
    logging.disable(logging.WARNING)
    async with utils.http_context.open():
        caller = TAMIL if args.tamil else CALLER
        voice = sarvam.TTS(speaker="rahul", target_language_code="ta-IN" if args.tamil else "en-IN", speech_sample_rate=RATE, output_audio_codec="wav")
        lines = await asyncio.gather(*(synth(voice, t) for t in caller))
        session, mic, spk = make_session(), Mic(), Speaker()
        session.input.audio, session.output.audio = mic, spk
        stages = {}

        @session.on("conversation_item_added")
        def _(ev):
            m = getattr(ev.item, "metrics", None) or {}
            for key in ("transcription_delay", "end_of_turn_delay", "llm_node_ttft", "tts_node_ttfb"):
                if key in m:
                    stages.setdefault(key, []).append(m[key])
            if args.lines and getattr(ev.item, "text_content", None):
                print(f"   {ev.item.role}: {ev.item.text_content}", flush=True)

        clinic = Clinic(":memory:")
        await session.start(agent=app.Receptionist(clinic))

        async def quiet():
            """Wait until the agent has finished talking."""
            calm = 0
            deadline = time.perf_counter() + 20
            while calm < 6 and time.perf_counter() < deadline:
                await asyncio.sleep(0.1)
                calm = calm + 1 if session.agent_state == "listening" and spk.start is None else 0

        await asyncio.wait_for(spk.first_heard.wait(), 20)
        await quiet()
        gaps, pauses = [], []
        for text, pcm in zip(caller, lines):
            spk.onsets.clear()
            spk.pauses.clear()
            spk.first_heard.clear()
            mic.pcm = pcm
            while len(mic.pcm):
                await asyncio.sleep(0.02)
            try:
                await asyncio.wait_for(spk.first_heard.wait(), 12)
            except asyncio.TimeoutError:
                print(f"   no reply to: {text}")
                continue
            await quiet()
            onsets = [t for t in spk.onsets if t > mic.last_voice]
            early = len(spk.onsets) - len(onsets)
            if early:
                print(f"   spoke over the caller during: {text}")
            if onsets:
                gaps.append(onsets[0] - mic.last_voice)
                pauses.append(max(spk.pauses, default=0.0))
        rows = clinic.con.execute("SELECT doctor,start,name,phone FROM appt").fetchall()
        for name, values in (("first sound", gaps), ("pause after it", pauses)):
            print(f"{args.label} {name}: median {statistics.median(values) * 1000:.0f} ms "
                  f"{[round(v * 1000) for v in values]}")
        print("   stages (median ms):", {k: round(statistics.median(v) * 1000) for k, v in stages.items()})
        print("   booked:", rows)
        await session.aclose()


asyncio.run(asyncio.wait_for(main(), 110))
