"""Keeps the line from going quiet, on either side.

- A short pre-recorded "Okay." plays the moment the caller finishes, covering the time the
  model needs. It is synthesised once per call and language, then played from memory.
- A caller who goes silent is asked twice, then the call ends politely.
- The delay of every reply is written to latency.jsonl.
"""
import asyncio
import itertools
import os
import re

import numpy as np
from livekit import rtc
from livekit.agents import Agent, RunContext, function_tool

from clinic_shared import log_event, log_latency

SILENCE_SECONDS = 7.0
ACKNOWLEDGE = os.getenv("ACKNOWLEDGE", "1") != "0"
REPLY_DELAY = 0.4
# People pause between groups of digits, so wait longer after asking for a number.
NUMBER_DELAY = 1.0
ASKS_NUMBER = re.compile(r"phone|number|digit|நம்பர்|எண்", re.I)
ACKS = {"english": ["Okay.", "Alright.", "Mm-hmm."], "tamil": ["சரி.", "ம்ம்.", "ஓகே."]}
NUDGES = {
    "english": ["Are you still there?", "I can't hear you. Please say something if you are on the line."],
    "tamil": ["ஹலோ, லைன்ல இருக்கீங்களா?", "உங்க குரல் கேட்கல. லைன்ல இருந்தா ஏதாவது சொல்லுங்க."],
}
GOODBYE = {
    "english": "I will end the call for now. Please call us again any time. Goodbye.",
    "tamil": "இப்போ அழைப்பை முடிக்கிறேன். எப்ப வேணாலும் மறுபடி அழைக்கலாம். நன்றி.",
}


def trimmed(frames):
    """Drop the silence around a clip: it would delay both the clip and the answer after it."""
    pcm = np.concatenate([np.frombuffer(f.data, np.int16) for f in frames])
    loud = np.flatnonzero(np.abs(pcm) > 300)
    if not len(loud):
        return frames
    rate = frames[0].sample_rate
    pcm = pcm[max(0, loud[0] - rate // 100): loud[-1] + rate // 20]
    step = rate // 50
    return [rtc.AudioFrame(c.tobytes(), rate, 1, len(c))
            for c in (pcm[i:i + step] for i in range(0, len(pcm), step))]


def digits_note(chat_ctx):
    """Count the digits the caller just said; small models miscount them.

    A number given in two parts is joined with the part before it.
    """
    said = [m for m in chat_ctx.items if getattr(m, "role", None) == "user"]
    if not said or said[-1] is not chat_ctx.items[-1]:
        return None
    parts = ["".join(c for c in m.text_content or "" if c.isdigit()) for m in said[-2:]]
    digits = parts[-1]
    if len(parts) == 2 and len(digits) < 10 and len(parts[0]) + len(digits) == 10:
        digits = "".join(parts)
    if len(digits) == 10:
        return f"The caller's complete 10-digit phone number is {digits}. Do not ask for it again."
    if 5 <= len(digits) < 10:
        return f"If that was a phone number, only {len(digits)} digits were heard: {digits}."
    return None


class ConversationMixin:
    ended_by_agent = False
    _silence = None
    _wired = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._acks, self._ack_order = {}, {}

    async def on_enter(self):
        if not self._wired:
            self._wired = True
            self._warm = asyncio.create_task(self._record_acks(self.language))
            self.session.on("user_state_changed", self._on_user_state)
            self.session.on("conversation_item_added", self._on_item)
        await super().on_enter()

    # --- acknowledgement -------------------------------------------------
    async def _record_acks(self, language):
        if language in self._acks or not self.session.tts or not ACKNOWLEDGE:
            return
        self._acks[language] = None  # being recorded
        clips = []
        for text in ACKS[language]:
            async with self.session.tts.synthesize(text) as stream:
                clips.append((text, trimmed([e.frame async for e in stream])))
        self._ack_order[language] = itertools.cycle(clips)
        self._acks[language] = clips

    def _use(self, language):
        super()._use(language)
        self._warm = asyncio.create_task(self._record_acks(language))

    async def llm_node(self, chat_ctx, tools, model_settings):
        """Open each answer to the caller with an acknowledgement, before the model replies."""
        last = chat_ctx.items[-1] if chat_ctx.items else None
        if getattr(last, "role", None) == "user" and (clips := self._clips()):
            yield next(clips)[0] + " "
        if note := digits_note(chat_ctx):
            chat_ctx = chat_ctx.copy()
            chat_ctx.add_message(role="system", content=note)
        async for chunk in Agent.default.llm_node(self, chat_ctx, tools, model_settings):
            yield chunk

    async def tts_node(self, text, model_settings):
        """Play the acknowledgement from memory while the rest is being synthesised."""
        clips = dict(self._acks.get(self.language) or ())
        text = aiter(text)
        head = ""
        async for chunk in text:
            head += chunk
            if head.strip() in clips or not any(c.startswith(head.strip()) for c in clips):
                break
        if frames := clips.get(head.strip()):
            for frame in frames:
                yield frame
            head = ""

        async def rest():
            if head:
                yield head
            async for chunk in text:
                yield chunk

        quiet = True
        async for frame in Agent.default.tts_node(self, rest(), model_settings):
            if quiet and np.abs(np.frombuffer(frame.data, np.int16)).max(initial=0) < 100:
                continue  # silence the voice service puts before the first word
            quiet = False
            yield frame

    def _clips(self):
        clips = self._acks.get(self.language)
        return self._ack_order[self.language] if clips else None

    # --- silent caller ---------------------------------------------------
    def _on_user_state(self, ev):
        if self._silence:
            self._silence.cancel()
            self._silence = None
        if ev.new_state == "away" and self.session.current_agent is self:
            self._silence = asyncio.create_task(self._handle_silence())

    async def _handle_silence(self):
        for text in NUDGES[self.language]:
            await self.session.say(text)
            await asyncio.sleep(SILENCE_SECONDS)
        log_event(self.call_id, "caller_silent")
        await self._hang_up(GOODBYE[self.language])

    async def _hang_up(self, text):
        await self.session.say(text, allow_interruptions=False)
        self.ended_by_agent = True
        self.session.shutdown()

    @function_tool()
    async def end_call(self, context: RunContext) -> None:
        """Say goodbye and hang up. Use only when the caller says they need nothing more."""
        text = {"english": "Thank you for calling. Goodbye.", "tamil": "அழைத்ததற்கு நன்றி. வணக்கம்."}
        if self.ended_by_agent:  # already saying goodbye
            return
        context.disallow_interruptions()
        self.session.say(text[self.language], allow_interruptions=False)
        self.ended_by_agent = True
        self.session.shutdown()

    # --- measurement -----------------------------------------------------
    def _on_item(self, ev):
        if getattr(ev.item, "role", None) == "assistant":
            said = ev.item.text_content or ""
            # Reading a number back is a yes/no question, so it keeps the short delay.
            asking = ASKS_NUMBER.search(said) and sum(c.isdigit() for c in said) < 10
            self.session.update_options(
                endpointing_opts={"min_delay": NUMBER_DELAY if asking else REPLY_DELAY})
        metrics = getattr(ev.item, "metrics", None) or {}
        stages = {k: round(metrics[k] * 1000) for k in (
            "transcription_delay", "end_of_turn_delay", "llm_node_ttft", "tts_node_ttfb",
            "e2e_latency") if k in metrics}
        if stages:
            log_latency(self.call_id, {"role": ev.item.role, **stages})
