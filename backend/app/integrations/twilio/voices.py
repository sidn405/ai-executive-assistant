"""Which Twilio text-to-speech voice says the assistant's words on a call.

Twilio does not connect a call whose voice name is wrong, so only names confirmed on Twilio's
own voice list are used (checked December 2026). Anything else gets Twilio's standard voice
for the language.
"""

from app.integrations.ports import Voice

# (language, gender, accent) -> (provider, voice). The accent None means the usual one.
CONFIRMED = {
    ("en-US", "female", "american"): ("Google", "en-US-Chirp3-HD-Aoede"),
    ("en-US", "male", "american"): ("Google", "en-US-Chirp3-HD-Charon"),
}
USUAL_ACCENT = {"en-US": "american"}


def twilio_voice(language: str, voice: Voice) -> tuple[str, str] | None:
    """The provider and voice to ask Twilio for, or None for Twilio's standard voice."""
    accent = voice.accent or USUAL_ACCENT.get(language)
    return CONFIRMED.get((language, voice.gender, accent or ""))
