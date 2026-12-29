"""Stream real HA providers while the conversation is still producing text.

Only the external transports are replaced. Each failure happens while the
provider's own background task is waiting for the end of the second sentence.
"""

import asyncio
import inspect
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from elevenlabs.core import ApiError
from hass_nabucasa.voice import Voice, VoiceReturnError
from homeassistant.components.cloud.tts import CloudTTSEntity
from homeassistant.components.elevenlabs.tts import ElevenLabsTTSEntity
from homeassistant.components.tts import TTSAudioRequest, TTSAudioResponse
from homeassistant.components.wyoming import tts as wyoming
from homeassistant.helpers import entity_registry as er

from custom_components.adaptive_tts.const import (
    CONF_BACKUP,
    CONF_ROUTING_RULES,
    DATA_ENTITIES,
    DOMAIN,
)
from tests_real_ha.providers import BACKUP, PRIMARY, rule

PREFIX = "Here is an update. The washing"
SUFFIX = " machine has finished."


class Reply:
    """Keep the original generator suspended until the next attempt reads it."""

    def __init__(self, *, stall: bool):
        self.stall = stall
        self.cancelled = asyncio.Event()
        self.waiting = asyncio.Event()
        self.resume = asyncio.Event()
        self.closed = asyncio.Event()
        self.failed = False

    async def stream(self):
        try:
            yield PREFIX
            self.waiting.set()
            await self.resume.wait()
            yield SUFFIX
        finally:
            self.closed.set()

    async def fail(self):
        await self.waiting.wait()
        self.failed = True
        if self.stall:
            # Finish the input so that only the transport is holding us up.
            self.resume.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.cancelled.set()

    async def backup(self, request):
        async def chunks():
            # The next read must wait on the *same* outstanding input.
            asyncio.get_running_loop().call_soon(self.resume.set)
            async for text in request.message_gen:
                yield text.encode()

        return TTSAudioResponse("mp3", chunks())


def cloud_provider(reply):
    cloud = Mock()
    cloud.client.prefs.tts_default_voice = ("en-US", "en-US-JennyNeural")
    cloud.voice = Voice(cloud)

    async def fail(**kwargs):
        await reply.fail()
        raise VoiceReturnError("Simulated outage")

    async def fail_chunks(**kwargs):
        await fail(**kwargs)
        yield b""  # Make the transport an async generator.

    # Earlier Cloud libraries request a complete WAV for each sentence.
    if hasattr(cloud.voice, "_async_tts_chunks"):
        cloud.voice._async_tts_chunks = fail_chunks
    else:
        cloud.voice.process_tts = fail
    return CloudTTSEntity(cloud)


def wyoming_provider(reply, entry, monkeypatch):
    client = AsyncMock()

    async def disconnect():
        await reply.fail()
        raise OSError("Simulated disconnect")

    client.read_event.side_effect = disconnect
    monkeypatch.setattr(wyoming, "AsyncTcpClient", lambda *args: client)
    voice = SimpleNamespace(
        name="amy", description="Amy", languages=["en-US"], installed=True
    )
    program = SimpleNamespace(
        name="Piper", installed=True, voices=[voice], supports_synthesize_streaming=True
    )
    service = SimpleNamespace(
        host="localhost", port=10200, info=SimpleNamespace(tts=[program])
    )
    # HA added a coordinator to the constructor after 2026.8.
    kwargs = {}
    if "coordinator" in inspect.signature(wyoming.WyomingTtsProvider).parameters:
        kwargs["coordinator"] = Mock()
    return wyoming.WyomingTtsProvider(config_entry=entry, service=service, **kwargs)


def elevenlabs_provider(reply):
    client = Mock()

    @asynccontextmanager
    async def stream(*, text, voice_id, **kwargs):
        if voice_id == "soft":
            await reply.fail()
            raise ApiError(status_code=400, body="Simulated rejection")

        async def data():
            reply.resume.set()
            yield text.encode()

        yield SimpleNamespace(data=data(), headers={})

    client.text_to_speech.with_raw_response.stream = stream
    model = SimpleNamespace(
        model_id="eleven_multilingual_v2",
        name="Test",
        languages=[SimpleNamespace(language_id="en-US")],
    )
    voices = [
        SimpleNamespace(voice_id=key, name=name)
        for key, name in (("soft", "Rachel"), ("default", "Amy"))
    ]
    settings = Mock()
    settings.model_dump_json.return_value = "{}"
    return ElevenLabsTTSEntity(client, model, voices, "default", "test", settings)


@pytest.mark.parametrize(
    "provider", ["cloud", "wyoming", "elevenlabs", "rule", "override"]
)
@pytest.mark.parametrize("stall", [False, True], ids=["reject", "timeout"])
async def test_real_background_reader_failure(
    hass, wrapper, provider, stall, monkeypatch
):
    """Retry the complete text exactly once with no reader left on the source."""
    entry, sources = wrapper
    reply = Reply(stall=stall)
    if provider == "cloud":
        primary = cloud_provider(reply)
    elif provider == "wyoming":
        primary = wyoming_provider(reply, entry, monkeypatch)
    else:
        primary = elevenlabs_provider(reply)
    primary.hass = hass
    sources[PRIMARY] = primary
    sources[BACKUP].async_supports_streaming_input = lambda: True
    sources[BACKUP].async_stream_tts_audio = reply.backup
    options = dict(entry.options)
    if provider == "rule":
        hass.states.async_set("input_boolean.night", "on")
        options[CONF_ROUTING_RULES] = [rule(name="Soft voice")]
    elif provider != "override":
        options[CONF_BACKUP] = BACKUP
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    entity = hass.data[DOMAIN][DATA_ENTITIES][entry.entry_id]
    if provider == "override":
        # Select a friendly label from ElevenLabs and send its actual ID through
        # the persistent override path, without configuring a backup.
        entity.status.refresh(catalog_changed=True)
        select = er.async_get(hass).async_get_entity_id(
            "select", DOMAIN, f"{entry.entry_id}_voice"
        )
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": select, "option": "en-US · Rachel"},
            blocking=True,
        )
        assert entity.persistent_voice_override.voice == "soft"
    supplied = {"voice": "soft"} if provider == "elevenlabs" else {}
    normal_retry = provider in ("rule", "override")
    if stall:
        monkeypatch.setattr(type(entity), "first_audio_timeout", 0.25)
    try:
        async with asyncio.timeout(5):
            result = await entity.async_stream_tts_audio(
                TTSAudioRequest("en-US", supplied, reply.stream())
            )
            # ElevenLabs strips spaces between separately synthesized sentences.
            separator = b" " if normal_retry else b""
            output = separator.join([part async for part in result.data_gen])
    finally:
        reply.resume.set()
    assert reply.failed
    if stall:
        assert reply.cancelled.is_set()
        assert entity.status.current["last_error"]["reason"] == "First audio timed out"
    assert reply.closed.is_set()
    assert output.decode() == PREFIX + SUFFIX
    last = entity.status.current["last"]
    assert last["provider"] == (PRIMARY if normal_retry else BACKUP)
    if provider == "override":
        assert last["reason"] == "Provider default"
        assert entity.persistent_voice_override.voice == "soft"
