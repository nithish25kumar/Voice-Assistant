"""Offline checks of the caller-facing behaviour; no speech or model services are used."""
import asyncio
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("SARVAM_API_KEY", "test")
import agent
import conversation_features as cf
from db import Clinic
from language_features import CHOICE
from livekit.agents import StopResponse


class FakeSession:
    tts = None

    def __init__(self):
        self.said, self.closed, self.delay = [], False, None

    def say(self, text, **_):
        self.said.append(text)
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        return done

    def shutdown(self):
        self.closed = True

    def update_options(self, endpointing_opts):
        self.delay = endpointing_opts["min_delay"]


@pytest.fixture
def desk(monkeypatch):
    session = FakeSession()
    monkeypatch.setattr(agent.Receptionist, "session", session)
    monkeypatch.setattr(cf, "log_event", lambda *a: None)
    monkeypatch.setattr(cf, "log_latency", lambda *a: None)
    monkeypatch.setattr(cf, "SILENCE_SECONDS", 0.01)
    return agent.Receptionist(Clinic(":memory:")), session


def test_silent_caller_is_asked_twice_then_call_ends(desk):
    r, session = desk
    asyncio.run(r._handle_silence())
    assert session.said == [*cf.NUDGES["english"], cf.GOODBYE["english"]]
    assert session.closed and r.ended_by_agent


def test_speaking_again_stops_the_silence_prompts(desk):
    r, session = desk
    session.current_agent = r

    async def run():
        r._on_user_state(SimpleNamespace(new_state="away"))
        await asyncio.sleep(0)
        r._on_user_state(SimpleNamespace(new_state="speaking"))
        await asyncio.sleep(0.05)

    asyncio.run(run())
    assert len(session.said) <= 1 and not session.closed


@pytest.mark.parametrize("said,waits", [
    ("What is your phone number?", True),
    ("I heard five digits. Could you repeat it?", True),
    ("Your phone number is 9 8 7 6 5 4 3 2 1 0. Is that right?", False),
    ("Which day would you like?", False),
])
def test_waits_longer_only_for_dictated_numbers(desk, said, waits):
    r, session = desk
    r._on_item(SimpleNamespace(item=SimpleNamespace(role="assistant", text_content=said)))
    assert session.delay == (cf.NUMBER_DELAY if waits else cf.REPLY_DELAY)


def test_language_choice_skips_the_model(desk):
    r, session = desk
    message = agent.llm.ChatMessage(role="user", content=["Tamil please."])
    with pytest.raises(StopResponse):
        asyncio.run(r.on_user_turn_completed(None, message))
    assert r.language == "tamil" and len(session.said) == 1


def test_longer_sentences_go_to_the_model():
    assert not any(p.fullmatch("English, and I need the dentist") for p in CHOICE.values())


def test_emergency_still_wins(desk):
    r, session = desk
    message = agent.llm.ChatMessage(role="user", content=["I have chest pain"])
    with pytest.raises(StopResponse):
        asyncio.run(r.on_user_turn_completed(None, message))
    assert "emergency" in session.said[0]


def test_availability_lists_what_is_taken():
    from datetime import timedelta
    clinic, d = Clinic(":memory:"), agent.now().date() + timedelta(days=1)
    if d.weekday() == 6:
        d += timedelta(days=1)
    clinic.book("Dr. Arun", str(d), "11:00", "Ravi", "9876543210")
    assert f"{d}, Dr. Arun: all free except 11:00" in agent.availability(clinic)


def test_acknowledgement_loses_its_silence():
    import numpy as np
    from livekit import rtc
    pcm = np.concatenate([np.zeros(4000), np.full(8000, 5000), np.zeros(4000)]).astype(np.int16)
    out = cf.trimmed([rtc.AudioFrame(pcm.tobytes(), 16000, 1, len(pcm))])
    assert 8000 <= sum(f.samples_per_channel for f in out) < 9100


@pytest.mark.parametrize("said,expect", [
    (["My number is 98765. 43210"], "9876543210"),
    (["98765", "43210."], "9876543210"),
    (["my number is 98765"], "only 5"),
    (["Monday at 11:00"], None),
])
def test_digits_are_counted_in_code(said, expect):
    ctx = agent.llm.ChatContext.empty()
    for text in said:
        ctx.add_message(role="assistant", content="Yes?")
        ctx.add_message(role="user", content=text)
    note = cf.digits_note(ctx)
    assert expect in note if expect else note is None
