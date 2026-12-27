"""Tests for the fallback logic and the entities."""

import asyncio
from unittest.mock import patch
from datetime import timedelta

import pytest

from homeassistant.components.tts import (
    async_get_media_source_audio,
    generate_media_source_id,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from custom_components.tts_fallback_chain.chain import strip_audio_tags
from custom_components.tts_fallback_chain.const import (
    DOMAIN,
    EVENT_SPOKEN,
    EVENT_STAGE_FAILED,
    EVENT_STAGE_SLOW,
)
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from .conftest import FakeTTS, quota_error

CHAIN = "tts.meine_kette"


async def setup_chain(hass: HomeAssistant, **overrides) -> MockConfigEntry:
    options = {
        "language": "de",
        "timeout": 5,
        "error_cooldown": 5,
        "quota_cooldown": 60,
        "stages": [
            {"entity_id": "tts.free", "voice": "callirrhoe"},
            {"entity_id": "tts.paid", "voice": "callirrhoe"},
            {"entity_id": "tts.cloud", "voice": "KatjaNeural"},
        ],
    }
    options.update(overrides)
    entry = MockConfigEntry(domain=DOMAIN, title="Meine Kette", data={}, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def speak(hass: HomeAssistant, message: str, language: str | None = None) -> bytes:
    media_id = generate_media_source_id(
        hass, message, engine=CHAIN, language=language, cache=False
    )
    _ext, data = await async_get_media_source_audio(hass, media_id)
    return data


async def test_entities_created(hass: HomeAssistant, fake_engines) -> None:
    await setup_chain(hass)
    assert hass.states.get(CHAIN) is not None
    assert hass.states.get("sensor.meine_kette_zuletzt_genutzter_tts_dienst") or hass.states.get(
        "sensor.meine_kette_last_used_tts_service"
    )
    tts_state = hass.states.get(CHAIN)
    assert tts_state.attributes["stages"] == ["tts.free", "tts.paid", "tts.cloud"]


async def test_first_stage_used(hass: HomeAssistant, fake_engines: dict[str, FakeTTS]) -> None:
    await setup_chain(hass)
    data = await speak(hass, "Hallo")
    assert data == b"Free:Hallo"
    call = fake_engines["free"].calls[0]
    assert call["options"]["voice"] == "callirrhoe"
    assert call["language"] == "de-DE"  # "de" matched to the engine's "de-DE"
    assert not fake_engines["paid"].calls
    assert not fake_engines["cloud"].calls


async def test_quota_error_falls_back_and_cools_down(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    entry = await setup_chain(hass)
    events = async_capture_events(hass, EVENT_STAGE_FAILED)
    fake_engines["free"].error = quota_error()

    assert await speak(hass, "Eins") == b"Paid:Eins"
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["quota_error"] is True
    assert events[0].data["entity_id"] == "tts.free"

    chain = entry.runtime_data
    stats = chain.stats[0]
    assert stats.cooldown_until is not None
    remaining = stats.cooldown_until - dt_util.utcnow()
    assert timedelta(minutes=59) < remaining <= timedelta(minutes=60)

    # During the cooldown the free stage is not asked at all.
    calls_before = len(fake_engines["free"].calls)
    assert await speak(hass, "Zwei") == b"Paid:Zwei"
    assert len(fake_engines["free"].calls) == calls_before

    # After the cooldown it is tried again.
    fake_engines["free"].error = None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=61))
    stats.cooldown_until = dt_util.utcnow() - timedelta(seconds=1)
    assert await speak(hass, "Drei") == b"Free:Drei"
    assert stats.cooldown_until is None


async def test_regular_error_short_cooldown(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    entry = await setup_chain(hass)
    fake_engines["free"].error = HomeAssistantError("Connection reset")
    assert await speak(hass, "Hallo") == b"Paid:Hallo"
    remaining = entry.runtime_data.stats[0].cooldown_until - dt_util.utcnow()
    assert timedelta(minutes=4) < remaining <= timedelta(minutes=5)


async def test_all_google_down_uses_cloud(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    await setup_chain(hass)
    fake_engines["free"].error = quota_error()
    fake_engines["paid"].error = HomeAssistantError("API key invalid")
    assert await speak(hass, "Hallo") == b"Cloud:Hallo"
    assert fake_engines["cloud"].calls[0]["options"]["voice"] == "KatjaNeural"

    sensor = next(
        state
        for state in hass.states.async_all("sensor")
        if state.entity_id.startswith("sensor.meine_kette")
    )
    assert sensor.state == "Cloud"
    assert sensor.attributes["stage"] == 3
    assert sensor.attributes["stages"][0]["failures"] == 1
    assert sensor.attributes["stages"][0]["in_cooldown"] is True


async def test_slow_stage_starts_next_without_pause(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    entry = await setup_chain(hass, timeout=0.2)
    slow_events = async_capture_events(hass, EVENT_STAGE_SLOW)
    failed_events = async_capture_events(hass, EVENT_STAGE_FAILED)
    fake_engines["free"].delay = 2
    assert await speak(hass, "Hallo") == b"Paid:Hallo"
    await hass.async_block_till_done()

    stats = entry.runtime_data.stats[0]
    assert stats.slow == 1
    assert stats.failures == 0
    assert stats.cooldown_until is None  # slow is not an error -> no pause
    assert [event.data["entity_id"] for event in slow_events] == ["tts.free"]
    assert not failed_events

    # The next announcement starts with the free stage again.
    fake_engines["free"].delay = 0
    assert await speak(hass, "Nochmal") == b"Free:Nochmal"


async def test_slow_stage_can_still_win(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    """A slow stage keeps running; if it finishes first, its audio is used."""
    entry = await setup_chain(hass, timeout=0.2)
    fake_engines["free"].delay = 0.6
    fake_engines["paid"].delay = 3
    fake_engines["cloud"].delay = 3
    assert await speak(hass, "Hallo") == b"Free:Hallo"
    # paid and cloud were started in parallel while free was still generating
    assert len(fake_engines["paid"].calls) == 1
    assert len(fake_engines["cloud"].calls) == 1
    chain = entry.runtime_data
    assert chain.last_stage_index == 0
    assert chain.stats[0].slow == 1
    assert chain.stats[0].successes == 1
    assert 0.5 < chain.stats[0].last_duration < 2


async def test_error_while_slow_stage_runs_starts_next_immediately(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    entry = await setup_chain(hass, timeout=0.2)
    fake_engines["free"].delay = 3
    fake_engines["paid"].error = HomeAssistantError("503 UNAVAILABLE high demand")
    assert await speak(hass, "Hallo") == b"Cloud:Hallo"
    chain = entry.runtime_data
    assert chain.stats[0].cooldown_until is None  # only slow
    assert chain.stats[1].cooldown_until is not None  # real error
    # cloud started right after the paid error, not after another timeout
    assert chain.stats[2].last_duration < 0.2


async def test_per_stage_timeout(hass: HomeAssistant, fake_engines: dict[str, FakeTTS]) -> None:
    await setup_chain(
        hass,
        timeout=0.1,
        stages=[
            {"entity_id": "tts.free", "voice": "callirrhoe", "timeout": 2},
            {"entity_id": "tts.paid", "voice": "callirrhoe"},
        ],
    )
    fake_engines["free"].delay = 0.4
    assert await speak(hass, "Hallo") == b"Free:Hallo"
    assert not fake_engines["paid"].calls


async def test_max_wait(hass: HomeAssistant, fake_engines: dict[str, FakeTTS]) -> None:
    entry = await setup_chain(hass, timeout=0.1, max_wait=0.5)
    for engine in fake_engines.values():
        engine.delay = 3
    with pytest.raises(HomeAssistantError, match="0.5 s"):
        await speak(hass, "Hallo")
    chain = entry.runtime_data
    assert all(stats.cooldown_until is None for stats in chain.stats)
    assert all(stats.slow == 1 for stats in chain.stats)


async def test_stages_in_cooldown_are_last_resort(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    entry = await setup_chain(hass)
    chain = entry.runtime_data
    for stats in chain.stats:
        stats.cooldown_until = dt_util.utcnow() + timedelta(hours=1)
    # Everything is cooling down -> still try in order instead of failing.
    assert await speak(hass, "Hallo") == b"Free:Hallo"


async def test_all_fail_raises(hass: HomeAssistant, fake_engines: dict[str, FakeTTS]) -> None:
    await setup_chain(hass)
    for engine in fake_engines.values():
        engine.error = HomeAssistantError("down")
    with pytest.raises(HomeAssistantError):
        await speak(hass, "Hallo")


async def test_missing_entity_is_skipped(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    await setup_chain(
        hass,
        stages=[{"entity_id": "tts.does_not_exist"}, {"entity_id": "tts.cloud"}],
    )
    assert await speak(hass, "Hallo") == b"Cloud:Hallo"
    # No voice configured -> engine default options, no voice key forced.
    assert "voice" not in fake_engines["cloud"].calls[0]["options"]


async def test_stage_language_and_extra_options(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    await setup_chain(
        hass,
        stages=[
            {
                "entity_id": "tts.cloud",
                "voice": "KatjaNeural",
                "language": "de-CH",
                "extra_options": {"audio_output": "mp3"},
            }
        ],
    )
    assert await speak(hass, "Hallo", language="en-US") == b"Cloud:Hallo"
    call = fake_engines["cloud"].calls[0]
    assert call["language"] == "de-CH"
    assert call["options"]["audio_output"] == "mp3"


async def test_reset_button(hass: HomeAssistant, fake_engines: dict[str, FakeTTS]) -> None:
    entry = await setup_chain(hass)
    fake_engines["free"].error = quota_error()
    await speak(hass, "Hallo")
    assert entry.runtime_data.stats[0].cooldown_until is not None

    button = next(
        state.entity_id
        for state in hass.states.async_all("button")
        if state.entity_id.startswith("button.meine_kette")
    )
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    assert entry.runtime_data.stats[0].cooldown_until is None


async def test_unload(hass: HomeAssistant, fake_engines) -> None:
    entry = await setup_chain(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def two_sentences(more_text: asyncio.Event | None = None):
    yield "Hallo. "
    if more_text is not None:
        await more_text.wait()
    yield "Wie geht's?"


async def test_streaming_stage_speaks_before_text_is_complete(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    entry = await setup_chain(
        hass, stages=[{"entity_id": "tts.stream"}, {"entity_id": "tts.cloud"}]
    )
    more_text = asyncio.Event()
    response = await entry.runtime_data.async_stream_tts_audio(two_sentences(more_text), "de")
    # Audio of the first sentence arrives while the LLM is still writing.
    assert await anext(response.data_gen) == b"Stream:Hallo. "
    more_text.set()
    assert [chunk async for chunk in response.data_gen] == [b"Stream:Wie geht's?"]
    assert not fake_engines["cloud"].calls

    # Home Assistant itself streams through the chain as well.
    assert await speak(hass, "Hallo") == b"Stream:Hallo"


async def test_streaming_error_before_audio_replays_text_to_next_stage(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    entry = await setup_chain(
        hass, stages=[{"entity_id": "tts.stream"}, {"entity_id": "tts.cloud"}]
    )
    fake_engines["stream"].error = HomeAssistantError(
        "status_code: 401, body: {'detail': {'status': 'quota_exceeded'}}"
    )
    response = await entry.runtime_data.async_stream_tts_audio(two_sentences(), "de")
    assert [chunk async for chunk in response.data_gen] == [b"Cloud:Hallo. Wie geht's?"]
    remaining = entry.runtime_data.stats[0].cooldown_until - dt_util.utcnow()
    assert remaining > timedelta(minutes=59)  # ElevenLabs quota -> quota cooldown


async def test_broken_text_does_not_pause_stages(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    entry = await setup_chain(
        hass, stages=[{"entity_id": "tts.stream"}, {"entity_id": "tts.cloud"}]
    )

    async def broken_llm():
        yield "Hallo"
        raise RuntimeError("LLM kaputt")

    response = await entry.runtime_data.async_stream_tts_audio(broken_llm(), "de")
    with pytest.raises(RuntimeError, match="LLM kaputt"):
        [chunk async for chunk in response.data_gen]
    assert all(stats.cooldown_until is None for stats in entry.runtime_data.stats)


async def test_audio_tags_only_for_engines_that_understand_them(
    hass: HomeAssistant, fake_engines: dict[str, FakeTTS]
) -> None:
    await setup_chain(hass)
    assert await speak(hass, "[warmly] Hallo [short pause] du.") == b"Free:Hallo du."

    with patch(
        "custom_components.tts_fallback_chain.chain.AUDIO_TAG_PLATFORMS", {"fake_tts"}
    ):
        assert await speak(hass, "[warmly] Hallo.") == b"Free:[warmly] Hallo."


async def test_strip_audio_tags_split_across_chunks() -> None:
    async def chunks(*parts: str):
        for part in parts:
            yield part

    async def joined(*parts: str) -> str:
        return "".join([chunk async for chunk in strip_audio_tags(chunks(*parts))])

    assert await joined("Hallo [whi", "spers] du. [la", "ughs]") == "Hallo du. "
    # A bracket that never closes or is far too long is ordinary text.
    assert await joined("Preis [", "siehe oben") == "Preis [siehe oben"
    long_text = "[" + "x" * 50 + "] Ende"
    assert await joined(long_text) == long_text


async def test_tone_instead_of_confirmation(hass: HomeAssistant, fake_engines) -> None:
    entry = await setup_chain(hass, tone_phrases="Erledigt, Okay")
    chain = entry.runtime_data
    spoken = async_capture_events(hass, EVENT_SPOKEN)

    extension, tone = await chain.async_get_tts_audio("Erledigt.", "de")
    assert extension == "wav" and tone[:4] == b"RIFF"
    _, whispered = await chain.async_get_tts_audio("[whispers] okay!", "de")
    assert whispered[:4] == b"RIFF" and whispered != tone
    assert not fake_engines["free"].calls
    assert [event.data["source"] for event in spoken] == ["tone", "tone"]

    assert b"Erledigt, aber" in await speak(hass, "Erledigt, aber das Bad fehlt.")
    assert spoken[-1].data["source"] == "tts.free"


async def test_tone_is_off_by_default(hass: HomeAssistant, fake_engines) -> None:
    await setup_chain(hass)
    assert await speak(hass, "Erledigt.") == b"Free:Erledigt."


async def test_tone_with_streamed_text(hass: HomeAssistant, fake_engines) -> None:
    entry = await setup_chain(
        hass, tone_phrases="Erledigt", stages=[{"entity_id": "tts.stream"}]
    )
    ended = asyncio.Event()

    async def answer(*chunks: str):
        for chunk in chunks:
            yield chunk
        await ended.wait()

    # A normal answer starts before its text is complete.
    response = await asyncio.wait_for(
        entry.runtime_data.async_stream_tts_audio(answer("Dra", "ußen"), "de"), 1
    )
    assert response.extension == "mp3"
    ended.set()
    response = await entry.runtime_data.async_stream_tts_audio(
        answer("[whis", "pers] Erle", "digt."), "de"
    )
    assert response.extension == "wav"


async def test_silence_for_text_without_words(hass: HomeAssistant, fake_engines) -> None:
    entry = await setup_chain(hass)
    chain = entry.runtime_data
    spoken = async_capture_events(hass, EVENT_SPOKEN)

    for text in ("[ignore]", " [ignore].\n", "…", ""):
        extension, audio = await chain.async_get_tts_audio(text, "de")
        assert extension == "wav" and audio[:4] == b"RIFF"
        assert not any(audio[44:])
    assert not fake_engines["free"].calls
    assert all(stats.cooldown_until is None for stats in chain.stats)
    assert {event.data["source"] for event in spoken} == {"silence"}


async def test_silence_with_streamed_text(hass: HomeAssistant, fake_engines) -> None:
    entry = await setup_chain(hass, stages=[{"entity_id": "tts.stream"}])
    ended = asyncio.Event()

    async def answer(*chunks: str):
        for chunk in chunks:
            yield chunk
        await ended.wait()

    # A leading tag does not hold back a normal answer.
    response = await asyncio.wait_for(
        entry.runtime_data.async_stream_tts_audio(answer("[war", "mly] ", "Hallo"), "de"), 1
    )
    assert response.extension == "mp3"
    ended.set()
    response = await entry.runtime_data.async_stream_tts_audio(answer("[ign", "ore]"), "de")
    assert response.extension == "wav"
