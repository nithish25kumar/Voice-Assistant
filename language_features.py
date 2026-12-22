"""English/Tamil selection for a LiveKit receptionist, using Sarvam speech.

Install:  pip install livekit-plugins-sarvam      Env: SARVAM_API_KEY
Use:      session = AgentSession(**sarvam_speech(), llm=your_llm)
          class ClinicReceptionist(LanguageMixin, SafetyHandoffAgent): ...
"""
import re

from livekit.agents import RunContext, StopResponse, function_tool
from livekit.plugins import sarvam

from clinic_shared import LANGUAGES

# v4-flash answers about 150 ms sooner than v3 but has no female Tamil voice.
VOICES = {
    "english": {"model": "bulbul:v4-flash", "speaker": "ritu_en_medical"},
    "tamil": {"model": "bulbul:v3", "speaker": "ritu"},
}
READY = {
    "english": "Sure. How can I help you today?",
    "tamil": "சரி, தமிழில் பேசலாம். நான் எப்படி உதவலாம்?",
}
# Only a bare choice such as "English please"; anything longer goes to the model.
CHOICE = {
    "english": re.compile(r"\W*(in )?(english|இங்கிலீஷ்|ஆங்கிலம்)( please)?\W*", re.I),
    "tamil": re.compile(r"\W*(in )?(tamil|thamizh|தமிழ்|தமிழில்)( please)?\W*", re.I),
}


def sarvam_speech() -> dict:
    return {
        # "unknown" = detect the spoken language, so STT never needs switching.
        # The frame counts end an utterance after about 0.25 s of quiet instead of 0.6 s.
        "stt": sarvam.STT(language="unknown", mode="codemix",
                          negative_frames_count=8, negative_frames_window=10,
                          keyterms=["Dr. Arun", "Dr. Priya", "appointment", "book it",
                                    "cancel", "reschedule", "dentist"]),
        "tts": sarvam.TTS(target_language_code="en-IN", min_buffer_size=30,
                          output_audio_codec="linear16", **VOICES["english"]),
    }


class LanguageMixin:
    language = "english"

    async def on_enter(self):
        await self.session.say(
            "Welcome. Would you like to continue in English or Tamil?")

    def _use(self, language: str) -> None:
        self.language = language
        if self.session.tts:  # absent in text-only tests
            self.session.tts.update_options(
                target_language_code=LANGUAGES[language], **VOICES[language])

    async def on_user_turn_completed(self, turn_ctx, new_message):
        """Answer a bare language choice at once, without two trips to the model."""
        said = new_message.text_content or ""
        for language, pattern in CHOICE.items():
            if pattern.fullmatch(said):
                self._use(language)
                ctx = self.chat_ctx.copy()
                ctx.items.append(new_message)
                ctx.add_message(role="system", content=self._reply_rule())
                await self.update_chat_ctx(ctx)
                self.session.say(READY[language])
                raise StopResponse()
        await super().on_user_turn_completed(turn_ctx, new_message)

    def _reply_rule(self) -> str:
        script = " written in Tamil script" if self.language == "tamil" else ""
        return f"From now on reply only in {self.language}{script}."

    @function_tool()
    async def set_language(self, context: RunContext, language: str) -> str:
        """Set the call language. Use when the caller chooses or asks to change it.

        Args:
            language: "english" or "tamil".
        """
        language = language.strip().lower()
        if language not in LANGUAGES:
            return "Only English and Tamil are supported. Ask the caller to pick one."
        self._use(language)
        return f"{self._reply_rule()} Continue where you left off."
