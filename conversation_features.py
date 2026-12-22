"""Keeps the line from going quiet, on either side.

- A short pre-recorded "Okay." plays the moment the caller finishes, covering the time the
  model needs. It is synthesised once per call and language, then played from memory.
- A caller who goes silent is asked twice, then the call ends politely.
- The delay of every reply is written to latency.jsonl.
"""
import asyncio
import itertools
import re

from livekit.agents import RunContext, function_tool

from clinic_shared import log_event, log_latency

SILENCE_SECONDS = 7.0
REPLY_DELAY = 0.25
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


class ConversationMixin:
    ended_by_agent = False
    _silence = None
    _wired = False

    async def on_enter(self):
        if not self._wired:
            self._wired = True
            self._acks = {}
            self._warm = asyncio.create_task(self._record_acks(self.language))
            self.session.on("user_state_changed", self._on_user_state)
            self.session.on("conversation_item_added", self._on_item)
        await super().on_enter()

    # --- acknowledgement -------------------------------------------------
    async def _record_acks(self, language):
        if language in self._acks or not self.session.tts:
            return
        self._acks[language] = None  # being recorded
        clips = []
        for text in ACKS[language]:
            async with self.session.tts.synthesize(text) as stream:
                clips.append((text, [e.frame async for e in stream]))
        self._acks[language] = itertools.cycle(clips)

    def _use(self, language):
        super()._use(language)
        self._warm = asyncio.create_task(self._record_acks(language))

    async def on_user_turn_completed(self, turn_ctx, new_message):
        await super().on_user_turn_completed(turn_ctx, new_message)  # may stop the reply
        if clips := getattr(self, "_acks", {}).get(self.language):
            text, frames = next(clips)

            async def play():
                for frame in frames:
                    yield frame

            self.session.say(text, audio=play(), add_to_chat_ctx=False)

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
