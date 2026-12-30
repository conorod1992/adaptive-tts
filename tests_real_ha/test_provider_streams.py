"""Stream real HA providers while the conversation is still producing text.

Only the external transports are replaced. Each failure happens while the
provider's own background task is waiting for the end of the second sentence.
"""

import asyncio
import base64
import inspect
import io
import wave
from contextlib import asynccontextmanager
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import openai
import pytest
from elevenlabs.core import ApiError
from hass_nabucasa.voice import Voice, VoiceReturnError
from homeassistant.components.cloud.tts import CloudTTSEntity
from homeassistant.components.elevenlabs.tts import ElevenLabsTTSEntity
from homeassistant.components.openai_conversation import tts as openai_tts
from homeassistant.components.tts import TTSAudioRequest, TTSAudioResponse
from homeassistant.components.wyoming import tts as wyoming
from homeassistant.config_entries import ConfigSubentry
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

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
            # Only the fallback can release the second sentence.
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
        if reply is None:
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as writer:
                writer.setparams((1, 2, 16000, 0, "NONE", ""))
                writer.writeframes(bytes(3200))
            return buffer.getvalue()
        await reply.fail()
        raise VoiceReturnError("Simulated outage")

    async def fail_chunks(**kwargs):
        yield await fail(**kwargs)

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


def elevenlabs_provider(reply, *, fail_all=False):
    client = Mock()

    @asynccontextmanager
    async def stream(*, text, voice_id, **kwargs):
        if fail_all or voice_id == "soft":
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


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("credits", "Provider quota exhausted"),
        ("access", "Provider refused request"),
        ("payment", "Provider refused request"),
        ("limit", "Provider rate limit reached"),
        ("network", "Provider connection failed"),
        ("timeout", "Provider timed out"),
        ("openai", "Provider connection failed"),
        ("openai_timeout", "Provider timed out"),
        ("openai_slow", None),
    ],
)
async def test_real_sdk_failures_and_slow_last_attempt(
    hass, wrapper, monkeypatch, fault, reason
):
    entry, sources = wrapper
    if fault.startswith("openai"):
        provider = openai_provider(fault)
        voice = "alloy"
    else:
        reply = Reply(stall=False)

        async def fail():
            if fault == "network":
                raise httpx.ConnectError("private")
            if fault == "timeout":
                raise httpx.ReadTimeout("private")
            raise ApiError(
                status_code={
                    "credits": 401,
                    "access": 403,
                    "payment": 402,
                    "limit": 429,
                }[fault],
                body={
                    "detail": {
                        "status": "quota_exceeded" if fault == "credits" else "private"
                    }
                },
            )

        reply.fail = fail
        provider = elevenlabs_provider(reply)
        voice = "soft"
    provider.hass = hass
    sources[PRIMARY] = provider
    if reason is not None:
        hass.states.async_set("input_boolean.night", "on")
    hass.config_entries.async_update_entry(
        entry, options={CONF_ROUTING_RULES: [rule(voice=voice)]}
    )
    await hass.async_block_till_done()
    entity = hass.data[DOMAIN][DATA_ENTITIES][entry.entry_id]
    if reason is None:
        monkeypatch.setattr(type(entity), "first_audio_timeout", 0.02)
        extension, data = await entity.async_get_tts_audio("Slow.", "en-US", {})
        if provider.async_supports_streaming_input():
            # Realtime returns WAV and leaves the final encode to Core.
            assert (
                extension == "wav"
                and data.startswith(b"RIFF")
                and data.endswith(bytes(4800))
            )
        else:
            assert (extension, data) == ("mp3", b"slow")
        assert not entity.status.last_error
        return
    for _ in range(2):
        if fault.startswith("openai"):
            with pytest.raises(HomeAssistantError):
                await entity.async_get_tts_audio("Speech.", "en-US", {})
        else:
            assert (await entity.async_get_tts_audio("Speech.", "en-US", {}))[
                1
            ] == b"Speech."
        assert entity.status.last_error["reason"] == reason
        assert not entity.status.current["rule_errors"]
        assert "private" not in str(entity.status.current)
    if not fault.startswith("openai"):
        assert entity.status.bypass("rule:night") == (fault in ("payment", "access"))


def openai_provider(fault=None, reply=None, voices=None):
    """Use Core's actual constructor and synthesis, replacing only SDK transports."""
    client = Mock()
    entry = MockConfigEntry(domain="openai_conversation")
    entry.runtime_data = client
    subentry = ConfigSubentry(
        subentry_type="tts",
        title="Speech",
        unique_id=None,
        data=MappingProxyType({openai_tts.CONF_CHAT_MODEL: "test"}),
    )
    provider = openai_tts.OpenAITTSEntity(entry, subentry)
    request = httpx.Request("POST", "https://example.invalid/")

    async def transport():
        if reply:
            # Realtime reads ahead only after the current sentence completes.
            reply.failed = True
            raise openai.APIConnectionError(request=request)
        if fault == "openai":
            raise openai.APIConnectionError(request=request)
        if fault == "openai_timeout":
            raise openai.APITimeoutError(request=request)
        if fault == "openai_slow":
            await asyncio.sleep(0.06)

    @asynccontextmanager
    async def create(**kwargs):
        if voices is not None:
            voices.append(kwargs["voice"])
        await transport()

        async def parts():
            yield b"slow"

        yield SimpleNamespace(iter_bytes=parts)

    @asynccontextmanager
    async def connect(**kwargs):
        connection = AsyncMock()

        async def events():
            if voices is not None:
                session = connection.session.update.await_args.kwargs["session"]
                voices.append(session["audio"]["output"]["voice"])
            await transport()
            yield SimpleNamespace(
                type="response.output_audio.delta",
                delta=base64.b64encode(bytes(4800)).decode(),
            )
            yield SimpleNamespace(
                type="response.done", response=SimpleNamespace(status="completed")
            )

        connection.__aiter__.side_effect = events
        yield connection

    client.audio.speech.with_streaming_response.create = create
    client.realtime.connect = connect
    return provider


async def test_openai_complete_reply_on_transport_failure(hass, wrapper):
    """Legacy sends full text, Realtime can fail with more input pending."""
    entry, sources = wrapper
    reply = Reply(stall=False)
    primary = openai_provider(reply=reply)
    primary.hass = hass
    sources[PRIMARY] = primary
    sources[BACKUP].async_supports_streaming_input = lambda: True
    sources[BACKUP].async_stream_tts_audio = reply.backup
    hass.config_entries.async_update_entry(entry, options={CONF_BACKUP: BACKUP})
    await hass.async_block_till_done()
    entity = hass.data[DOMAIN][DATA_ENTITIES][entry.entry_id]
    if not primary.async_supports_streaming_input():
        reply.resume.set()
    async with asyncio.timeout(5):
        result = await entity.async_stream_tts_audio(
            TTSAudioRequest("en-US", {"voice": "alloy"}, reply.stream())
        )
        assert (
            b"".join([chunk async for chunk in result.data_gen]).decode()
            == PREFIX + SUFFIX
        )
    assert reply.failed
    assert entity.status.last_error["reason"] == "Provider connection failed"
    assert entity.status.last["provider"] == BACKUP


@pytest.mark.parametrize("provider", ["cloud", "elevenlabs", "openai"])
@pytest.mark.parametrize(
    "prefix",
    [
        ["Let me check."],
        ["Let me check", ".", " "],
        ["Ask Dr."],
        ["The temperature is 21."],
        ["He said “Hello.”"],
    ],
)
async def test_healthy_provider_waits_for_assist(
    hass, wrapper, monkeypatch, provider, prefix
):
    """A tool call can pause longer than the limit at a potential boundary."""
    entry, sources = wrapper
    primary = {
        "cloud": lambda: cloud_provider(None),
        "elevenlabs": lambda: elevenlabs_provider(Reply(stall=False)),
        "openai": openai_provider,
    }[provider]()
    primary.hass = hass
    sources[PRIMARY] = primary
    hass.config_entries.async_update_entry(entry, options={CONF_BACKUP: BACKUP})
    await hass.async_block_till_done()
    entity = hass.data[DOMAIN][DATA_ENTITIES][entry.entry_id]
    monkeypatch.setattr(type(entity), "first_audio_timeout", 0.1)

    async def delayed():
        for fragment in prefix:
            yield fragment
        await asyncio.sleep(0.2)
        yield " The answer is ready."

    async with asyncio.timeout(5):
        response = await entity.async_stream_tts_audio(
            TTSAudioRequest("en-US", {}, delayed())
        )
        assert b"".join([part async for part in response.data_gen])
    assert not sources[BACKUP].calls
    assert entity.status.last["provider"] == PRIMARY
    assert entity.status.last_error is None


async def test_openai_requested_voice(hass, wrapper):
    """Check the voice sent to either the Speech or Realtime SDK boundary."""
    entry, sources = wrapper
    voices = []
    provider = openai_provider(voices=voices)
    provider.hass = hass
    sources[PRIMARY] = provider
    hass.config_entries.async_update_entry(entry, options={CONF_ROUTING_RULES: []})
    await hass.async_block_till_done()
    entity = hass.data[DOMAIN][DATA_ENTITIES][entry.entry_id]
    extension, data = await entity.async_get_tts_audio(
        "Hello.", "en-US", {"voice": "echo"}
    )
    assert voices == ["echo"]
    if provider.async_supports_streaming_input():
        with wave.open(io.BytesIO(data)) as wav:
            assert extension == "wav"
            assert wav.getframerate() == 24000
            assert wav.readframes(2400) == bytes(4800)
    else:
        assert (extension, data) == ("mp3", b"slow")


@pytest.mark.parametrize("provider", ["cloud", "elevenlabs"])
async def test_long_live_stall_uses_same_scope_for_followups(
    hass, wrapper, monkeypatch, provider
):
    """Real background readers can consume a long prefix before stalling."""
    entry, sources = wrapper
    reply = Reply(stall=True)
    calls = []

    async def hang():
        calls.append(1)
        await asyncio.Event().wait()

    reply.fail = hang
    primary = (
        cloud_provider(reply)
        if provider == "cloud"
        else elevenlabs_provider(reply, fail_all=True)
    )
    primary.hass = hass
    sources[PRIMARY] = primary
    hass.config_entries.async_update_entry(entry, options={CONF_BACKUP: BACKUP})
    await hass.async_block_till_done()
    entity = hass.data[DOMAIN][DATA_ENTITIES][entry.entry_id]
    monkeypatch.setattr(type(entity), "first_audio_timeout", 0.15)

    async def text():
        yield "Here is an update. " + "The washing machine " * 30
        yield "has finished."

    options = {}
    async with asyncio.timeout(6):
        for _ in range(6):
            result = await entity.async_stream_tts_audio(
                TTSAudioRequest("en-US", options, text())
            )
            assert b"".join([part async for part in result.data_gen]) == b"piper"
    assert len(calls) == 2
    assert "stream:primary" in entity.status.current["retry_at"]
    assert "live replies" in entity.status.current["primary_error"]
