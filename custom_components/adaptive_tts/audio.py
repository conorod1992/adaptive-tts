"""Validate provider output and retry only before the first byte of speech."""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, Callable, Iterator

from homeassistant.components.tts import (
    TextToSpeechEntity,
    TTSAudioRequest,
    TTSAudioResponse,
)
from homeassistant.exceptions import HomeAssistantError

from .policy import ResolvedRequest

_LOGGER = logging.getLogger(__name__)


class ReplayText:
    """Retain the consumed text prefix only until the first audio is available."""

    def __init__(self, source: AsyncGenerator[str]) -> None:
        self.source = source
        self.prefix: list[str] = []
        self.can_retry = True
        self._size = 0

    def commit(self) -> None:
        self.can_retry = False
        self.prefix.clear()

    async def read(self) -> AsyncGenerator[str]:
        # A retry can emit its first audio while still replaying text.
        # commit() then clears the buffer, so iterate an independent snapshot.
        for part in tuple(self.prefix):
            yield part
        try:
            async for part in self.source:
                if self.can_retry:
                    self._size += len(part)
                    if self._size > 65536 or len(self.prefix) >= 4096:
                        self.commit()
                    else:
                        self.prefix.append(part)
                yield part
        except Exception:
            # An input error must never cause a partial message to be replayed.
            self.commit()
            raise


async def _checked_audio(
    provider_id: str, chunks: AsyncGenerator[bytes]
) -> AsyncGenerator[bytes]:
    """Do not forward malformed chunks or accept empty output."""
    received = False
    try:
        async for chunk in chunks:
            if not isinstance(chunk, bytes):
                raise HomeAssistantError(
                    f"Invalid TTS audio chunk returned by {provider_id}"
                )
            if chunk:
                received = True
                yield chunk
    except HomeAssistantError:
        raise
    except Exception as err:
        raise HomeAssistantError(
            f"Streaming TTS audio failed in {provider_id}: {err}"
        ) from err
    if not received:
        raise HomeAssistantError(f"No TTS audio returned by {provider_id}")


async def _generate(
    provider: TextToSpeechEntity, request: ResolvedRequest, text: ReplayText
) -> TTSAudioResponse:
    """Adapt both provider contracts, including streaming-only providers."""
    provider_id = request.underlying_entity_id
    try:
        streaming = provider.async_supports_streaming_input()
    except Exception as err:
        raise HomeAssistantError(
            f"Could not read TTS streaming capability from {provider_id}: {err}"
        ) from err

    if streaming:
        response = await provider.async_stream_tts_audio(
            TTSAudioRequest(request.language, dict(request.options), text.read())
        )
        if (
            not isinstance(response, TTSAudioResponse)
            or not isinstance(response.extension, str)
            or not response.extension
            or not hasattr(response.data_gen, "__aiter__")
        ):
            raise HomeAssistantError(
                f"Invalid streaming TTS response returned by {provider_id}"
            )
        return TTSAudioResponse(
            response.extension, _checked_audio(provider_id, response.data_gen)
        )

    message = "".join([part async for part in text.read()])
    result = await provider.async_get_tts_audio(
        message, request.language, dict(request.options)
    )
    if not isinstance(result, tuple) or len(result) != 2:
        raise HomeAssistantError(f"Invalid TTS audio returned by {provider_id}")
    extension, data = result
    if not extension or not data:
        raise HomeAssistantError(f"No TTS audio returned by {provider_id}")
    if not isinstance(extension, str) or not isinstance(data, bytes):
        raise HomeAssistantError(f"Invalid TTS audio returned by {provider_id}")

    async def single_chunk():
        yield data

    return TTSAudioResponse(extension, single_chunk())


async def _prepend(first: bytes, rest: AsyncGenerator[bytes]) -> AsyncGenerator[bytes]:
    yield first
    async for chunk in rest:
        yield chunk


async def synthesize(
    attempts: Iterator[ResolvedRequest],
    provider_for: Callable[[str], TextToSpeechEntity | None],
    source: AsyncGenerator[str],
    on_failure: Callable[[ResolvedRequest], None],
) -> tuple[ResolvedRequest, TTSAudioResponse]:
    """Try a routed voice, normal settings, then the optional backup.

    Prime the generator before exposing a format to Core. If it fails after
    this point the error propagates, without duplicating any audible speech.
    """
    text = ReplayText(source)
    failure: HomeAssistantError | None = None
    for request in attempts:
        provider_id = request.underlying_entity_id
        try:
            provider = provider_for(provider_id)
            if provider is None or not provider.available:
                raise HomeAssistantError(
                    f"Underlying TTS entity {provider_id} is unavailable"
                )
            response = await _generate(provider, request, text)
            first = await anext(response.data_gen)
        except Exception as err:
            on_failure(request)
            failure = (
                err
                if isinstance(err, HomeAssistantError)
                else HomeAssistantError(
                    f"TTS generation failed in {provider_id}: {err}"
                )
            )
            if not text.can_retry:
                if failure is err:
                    raise
                raise failure from err
            _LOGGER.debug(
                "TTS attempt failed for %s (%s)", provider_id, type(err).__name__
            )
            continue
        text.commit()
        return request, TTSAudioResponse(
            response.extension, _prepend(first, response.data_gen)
        )
    if failure:
        raise failure
    raise HomeAssistantError("No compatible TTS provider available")
