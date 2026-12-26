"""Constants for the TTS Fallback Chain integration."""

from typing import Final

DOMAIN: Final = "tts_fallback_chain"

CONF_STAGES: Final = "stages"
CONF_ENTITY_ID: Final = "entity_id"
CONF_VOICE: Final = "voice"
CONF_LANGUAGE: Final = "language"
CONF_EXTRA_OPTIONS: Final = "extra_options"
CONF_TIMEOUT: Final = "timeout"
CONF_MAX_WAIT: Final = "max_wait"
CONF_ERROR_COOLDOWN: Final = "error_cooldown"
CONF_QUOTA_COOLDOWN: Final = "quota_cooldown"
# Comma separated answers that are played as a short tone instead of speech.
CONF_TONE_PHRASES: Final = "tone_phrases"
CONF_REDEFINE_STAGES: Final = "redefine_stages"

DEFAULT_NAME: Final = "TTS Fallback-Kette"
# Seconds a stage may take before the next stage is started in parallel. The
# slow stage keeps running; whichever stage delivers audio first wins.
DEFAULT_TIMEOUT: Final = 20
# Seconds after which the whole request gives up.
DEFAULT_MAX_WAIT: Final = 120
DEFAULT_ERROR_COOLDOWN: Final = 5  # minutes
DEFAULT_QUOTA_COOLDOWN: Final = 60  # minutes

# Substrings (lower case) in an error message that indicate an exhausted quota
# or a rate limit, e.g. Gemini's "429 RESOURCE_EXHAUSTED".
QUOTA_ERROR_MARKERS: Final = (
    "429",
    "resource_exhausted",
    "resource exhausted",
    "quota",
    "rate limit",
    "ratelimit",
    "rate_limit",
    "too many requests",
)

# Integrations whose TTS understands audio tags like "[whispers]". All other
# stages get the text without the tags, so they are not read out loud.
AUDIO_TAG_PLATFORMS: Final = frozenset({"elevenlabs"})

EVENT_STAGE_FAILED: Final = f"{DOMAIN}_stage_failed"
EVENT_STAGE_SLOW: Final = f"{DOMAIN}_stage_slow"
EVENT_ALL_STAGES_FAILED: Final = f"{DOMAIN}_all_stages_failed"
EVENT_SPOKEN: Final = f"{DOMAIN}_spoken"
