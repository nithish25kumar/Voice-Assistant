"""English/Tamil selection for a LiveKit receptionist, using Sarvam speech.

Install:  pip install livekit-plugins-sarvam      Env: SARVAM_API_KEY
Use:      session = AgentSession(**sarvam_speech(), llm=your_llm)
          class ClinicReceptionist(LanguageMixin, SafetyHandoffAgent): ...
"""
from livekit.agents import RunContext, function_tool
from livekit.plugins import sarvam

LANGUAGES = {"english": "en-IN", "tamil": "ta-IN"}


def sarvam_speech() -> dict:
    return {
        # "unknown" = detect the spoken language, so STT never needs switching.
        "stt": sarvam.STT(language="unknown", mode="codemix"),
        "tts": sarvam.TTS(target_language_code="en-IN", speaker="ritu"),
    }


class LanguageMixin:
    language = "english"

    async def on_enter(self):
        await self.session.say(
            "Welcome. Would you like to continue in English or Tamil?")

    @function_tool()
    async def set_language(self, context: RunContext, language: str) -> str:
        """Set the call language. Use when the caller chooses or asks to change it.

        Args:
            language: "english" or "tamil".
        """
        code = LANGUAGES.get(language.strip().lower())
        if code is None:
            return "Only English and Tamil are supported. Ask the caller to pick one."
        self.language = language.strip().lower()
        self.session.tts.update_options(target_language_code=code)
        return (f"From now on reply only in {self.language}"
                f"{' written in Tamil script' if code == 'ta-IN' else ''}. "
                "Continue where you left off.")