"""Audio made without an engine: a tone for "Erledigt.", silence for no words."""

from array import array
from functools import cache
import io
import math
import re
import sys
import wave

SAMPLE_RATE = 24000
# (start in s, frequency in Hz): two soft rising notes, E5 and A5.
_NOTES = ((0.0, 659.26), (0.09, 880.0))
_DURATION = 0.42
_LOUD = 0.35
_QUIET = 0.08
_SILENCE = 0.1

_TAG = re.compile(r"\[[^\[\]\n]{1,40}\]")
_OPEN_TAG = re.compile(r"\[[^\[\]\n]{0,40}$")
_NO_WORD = re.compile(r"[\W_]+")


def normalize(text: str) -> str:
    """Reduce a text to its words: no audio tags, punctuation or case."""
    return _NO_WORD.sub(" ", _TAG.sub(" ", text)).strip().casefold()


def parse_phrases(value: str | None) -> frozenset[str]:
    """Read the comma separated phrases from the options."""
    return frozenset(filter(None, map(normalize, (value or "").split(","))))


def may_become_phrase(text: str, phrases: frozenset[str]) -> bool:
    """Return True if an unfinished text could still turn into a phrase."""
    start = normalize(_OPEN_TAG.sub("", text))
    return any(phrase.startswith(start) for phrase in phrases)


def is_whispered(text: str) -> bool:
    """Return True if the text asks for a quiet voice."""
    return any("whisper" in tag.casefold() for tag in _TAG.findall(text))


@cache
def chime(quiet: bool) -> bytes:
    """Return the tone as a WAV file."""
    volume = _QUIET if quiet else _LOUD
    samples = array("h")
    for index in range(int(_DURATION * SAMPLE_RATE)):
        now = index / SAMPLE_RATE
        value = 0.0
        for start, frequency in _NOTES:
            if (age := now - start) >= 0:
                attack = min(1.0, age / 0.008)
                value += attack * math.exp(-age * 11) * math.sin(math.tau * frequency * age)
        fade = min(1.0, (_DURATION - now) / 0.03)
        samples.append(int(32767 * volume * fade * value / len(_NOTES) * 1.4))
    return _wav(samples)


@cache
def silence() -> bytes:
    """Return a short silence as a WAV file, for answers without any words."""
    return _wav(array("h", [0]) * int(_SILENCE * SAMPLE_RATE))


def _wav(samples: array) -> bytes:
    """Return 16 bit mono samples as a WAV file."""
    if sys.byteorder == "big":
        samples.byteswap()
    with io.BytesIO() as buffer:
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(SAMPLE_RATE)
            wav.writeframes(samples.tobytes())
        return buffer.getvalue()
