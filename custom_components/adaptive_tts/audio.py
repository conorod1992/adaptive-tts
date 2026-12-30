"""Validate provider output and retry only before the first byte of speech."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable, Iterator

from aiohttp import ClientConnectionError
from homeassistant.components.tts import (
    TextToSpeechEntity,
    TTSAudioRequest,
    TTSAudioResponse,
)
from homeassistant.exceptions import HomeAssistantError

from .policy import (
    LONG_MESSAGE_CHARS,
    LONG_PROVIDER_TIMEOUT,
    LONG_TIMEOUT,
    ResolvedRequest,
)

_LOGGER = logging.getLogger(__name__)


class EmptyAudio(HomeAssistantError):
    """The provider generated no playable content for this message."""


def _failure_reason(error: BaseException) -> str:
    """Classify wrapped transport errors without exposing exception content."""
    fallback = "Speech generation failed"
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, EmptyAudio):
            return "No audio returned"
        # Avoid importing optional provider SDKs just to inspect their errors.
        names = {cls.__name__ for cls in type(error).__mro__}
        if isinstance(error, TimeoutError) or names & {
            "APITimeoutError",
            "TimeoutException",
        }:
            return "Provider timed out"
        if isinstance(error, (ConnectionError, ClientConnectionError)) or names & {
            "APIConnectionError",
            "TransportError",
        }:
            return "Provider connection failed"
        status = getattr(error, "status_code", None) or getattr(error, "status", None)
        body = getattr(error, "body", None)
        detail = body.get("detail", body) if isinstance(body, dict) else {}
        code = (
            detail.get("status") or detail.get("code")
            if isinstance(detail, dict)
            else None
        )
        if code in (
            "quota_exceeded",
            "insufficient_quota",
            "billing_hard_limit_reached",
        ):
            return "Provider quota exhausted"
        if code in ("invalid_api_key", "invalid_authentication"):
            return "Provider access denied"
        if status in (402, 403):
            return "Provider refused request"
        if "VoiceReturnError" in names:
            fallback = "Cloud speech request failed"
        if status == 401:
            return "Provider access denied"
        if status == 429:
            return "Provider rate limit reached"
        if isinstance(status, int) and status >= 500:
            return "Provider service error"
        error = error.__cause__ or error.__context__
    return fallback


class ReplayText:
    """One demand-driven source reader, one independent cursor per attempt.

    Cloud and Wyoming can keep a writer alive after audio fails. ElevenLabs
    can cancel its reader mid-token. Neither task may own, cancel or compete
    for the original conversation generator.
    """

    def __init__(self, source: AsyncGenerator[str]) -> None:
        self.source = source
        self.can_retry = True
        self._parts: list[str] = []
        self._size = self._cursor = self._attempt = 0
        self._need = asyncio.Event()
        self._ready = asyncio.Event()
        self._done = self._pulling = False
        self._reader: asyncio.Task | None = None
        self._timer: asyncio.Timeout | None = None
        self.error: Exception | asyncio.CancelledError | None = None

    def begin(self, timer: asyncio.Timeout) -> None:
        self._attempt += 1
        self._cursor = 0
        self._timer = timer
        self.detector = None
        self.chunk_stream = self.input_ready = False
        self._ready.set()  # Retire a failed provider's waiting reader.

    def streaming_input(self, provider: TextToSpeechEntity) -> None:
        """Mirror known buffering contracts without changing the text stream."""
        module = type(provider).__module__
        self.chunk_stream = module == "homeassistant.components.wyoming.tts"
        if module in {
            "homeassistant.components.cloud.tts",
            "homeassistant.components.elevenlabs.tts",
            "homeassistant.components.openai_conversation.tts",
        }:
            # Use the integration's own sentence-stream version, without
            # imposing another dependency on unrelated providers.
            try:
                from sentence_stream import SentenceBoundaryDetector
            except ImportError:
                return
            self.detector = SentenceBoundaryDetector()

    def finish_attempt(self) -> None:
        self._timer = None

    def commit(self) -> None:
        self.can_retry = False
        # A retry may emit audio before it has consumed the entire prefix.
        del self._parts[: self._cursor]
        self._cursor = 0

    async def _pump(self) -> None:
        try:
            while True:
                await self._need.wait()
                self._need.clear()
                self._pulling = True
                try:
                    part = await anext(self.source)
                except StopAsyncIteration:
                    return
                self._size += len(part)
                if self.can_retry and (self._size > 65536 or len(self._parts) >= 4096):
                    self.commit()
                    if self._timer and not self._timer.expired():
                        self._timer.reschedule(None)
                self._pulling = False
                self._parts.append(part)
                self._ready.set()
        except (Exception, asyncio.CancelledError) as err:
            self.error = err
            self.can_retry = False
        finally:
            self._done = True
            self._ready.set()

    def read(self) -> AsyncGenerator[str]:
        # Bind now, even if a background task starts iterating much later.
        return self._read(self._attempt)

    async def _read(self, attempt: int) -> AsyncGenerator[str]:
        while attempt == self._attempt:
            if self._cursor < len(self._parts):
                part = self._parts[self._cursor]
                self._cursor += 1
                if not self.can_retry and self._cursor == len(self._parts):
                    self._parts.clear()
                    self._cursor = 0
                if not self.input_ready and self._timer is not None and self.can_retry:
                    if self.detector is not None:
                        self.input_ready = any(
                            sentence.strip()
                            for sentence in self.detector.add_chunk(part)
                        )
                    elif self.chunk_stream:
                        self.input_ready = bool(part.strip())
                yield part
                continue
            if self._done:
                return

            self._ready.clear()
            if not self._pulling and not self._done:
                self._need.set()
            if self._reader is None:
                self._reader = asyncio.create_task(
                    self._pump(), name="adaptive_tts_text_reader"
                )

            # Pause while waiting for complete input or the first sentence.
            # Keep the *remaining* budget across fragments, never reset it.
            timer = self._timer
            if (
                not self.input_ready
                and timer
                and not timer.expired()
                and (deadline := timer.when()) is not None
            ):
                remaining = deadline - asyncio.get_running_loop().time()
                timer.reschedule(None)
                try:
                    await self._ready.wait()
                finally:
                    if self.can_retry and timer is self._timer and not timer.expired():
                        timer.reschedule(asyncio.get_running_loop().time() + remaining)
            else:
                await self._ready.wait()

    async def close(self) -> None:
        self._attempt += 1
        self._ready.set()
        if self._reader:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
        if close := getattr(self.source, "aclose", None):
            await close()

    def check_input(self) -> None:
        if self.error is not None:
            raise self.error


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
    finally:
        # A listener can disconnect after the first chunk. Release the
        # provider's socket/writer immediately, even when it still has audio.
        if close := getattr(chunks, "aclose", None):
            await close()
    if not received:
        raise EmptyAudio(f"No TTS audio returned by {provider_id}")


async def _generate(
    provider: TextToSpeechEntity,
    request: ResolvedRequest,
    text: ReplayText,
    streaming: bool,
) -> TTSAudioResponse:
    """Adapt both provider contracts, including streaming-only providers."""
    provider_id = request.underlying_entity_id
    if streaming:
        text.streaming_input(provider)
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
    text.check_input()
    result = await provider.async_get_tts_audio(
        message, request.language, dict(request.options)
    )
    if not isinstance(result, tuple) or len(result) != 2:
        raise HomeAssistantError(f"Invalid TTS audio returned by {provider_id}")
    extension, data = result
    if not extension or not data:
        raise EmptyAudio(f"No TTS audio returned by {provider_id}")
    if not isinstance(extension, str) or not isinstance(data, bytes):
        raise HomeAssistantError(f"Invalid TTS audio returned by {provider_id}")

    async def single_chunk():
        yield data

    return TTSAudioResponse(extension, single_chunk())


async def _prepend(
    first: bytes,
    rest: AsyncGenerator[bytes],
    text: ReplayText,
    on_error: Callable[[], None],
    on_success: Callable[[], None],
) -> AsyncGenerator[bytes]:
    try:
        # Enter this cleanup scope before handing the stream to Core. An
        # unstarted async generator ignores aclose(), leaking a waiting reader
        # if a listener disconnects between synthesis and the first read.
        yield b""
        yield first
        async for chunk in rest:
            text.check_input()
            yield chunk
        text.check_input()
    except Exception:
        if text.error is None:
            on_error()
        raise
    else:
        on_success()
    finally:
        try:
            await rest.aclose()
        finally:
            await text.close()


async def synthesize(
    attempts: Iterator[ResolvedRequest],
    provider_for: Callable[[str], TextToSpeechEntity | None],
    source: AsyncGenerator[str],
    on_failure: Callable[[ResolvedRequest, str], None],
    on_finish: Callable[[ResolvedRequest | None], None],
    first_audio_seconds: float = 15,
) -> tuple[ResolvedRequest, TTSAudioResponse]:
    """Prime each attempt within its provider budget, before exposing audio."""
    text = ReplayText(source)
    failure: HomeAssistantError | None = None
    committed = False
    try:
        choices = list(attempts)
        for index, request in enumerate(choices, 1):
            provider_id = request.underlying_entity_id
            timer = None
            try:
                provider = provider_for(provider_id)
                if provider is None or not provider.available:
                    raise HomeAssistantError(
                        f"Underlying TTS entity {provider_id} is unavailable"
                    )
                # A cooling provider or rule remains a last resort for an
                # explicit failure, never a reason to cancel working speech.
                alternatives = [c for c in choices[index:] if not c.deferred]
                budget = first_audio_seconds if alternatives else None
                try:
                    streaming = provider.async_supports_streaming_input()
                except Exception as err:
                    raise HomeAssistantError(
                        f"Could not read TTS streaming capability from {provider_id}"
                        f": {err}"
                    ) from err
                if (
                    budget
                    and not streaming
                    and request.rule
                    and all(c.underlying_entity_id == provider_id for c in alternatives)
                ):
                    # A batch engine returns nothing until the whole message
                    # is ready. Allow extra time before abandoning a rule voice.
                    budget *= 4
                async with asyncio.timeout(budget) as timer:
                    text.begin(timer)
                    try:
                        response = await _generate(provider, request, text, streaming)
                        first = await anext(response.data_gen)
                        text.check_input()
                    finally:
                        text.finish_attempt()
            except Exception as err:
                if text.error is not None:
                    if isinstance(text.error, asyncio.CancelledError):
                        raise text.error from None
                    raise HomeAssistantError(
                        f"Interrupted TTS input: {text.error}"
                    ) from text.error
                reason = _failure_reason(err)
                if timer and timer.expired():
                    reason = "First audio timed out"
                if (
                    reason == "First audio timed out"
                    and text._size >= LONG_MESSAGE_CHARS
                ):
                    reason = LONG_TIMEOUT
                elif (
                    reason == "Provider timed out" and text._size >= LONG_MESSAGE_CHARS
                ):
                    reason = LONG_PROVIDER_TIMEOUT
                on_failure(request, reason)
                failure = (
                    err
                    if isinstance(err, HomeAssistantError)
                    else HomeAssistantError(f"{reason} in {provider_id}: {err}")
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

            def interrupted(request=request):
                on_failure(request, "Audio stream interrupted")
                on_finish(None)

            audio = _prepend(
                first,
                response.data_gen,
                text,
                interrupted,
                lambda request=request: on_finish(request),
            )
            await anext(audio)  # Internal sentinel, never sent to the listener.
            committed = True
            return request, TTSAudioResponse(response.extension, audio)
        if failure:
            raise failure
        raise HomeAssistantError("No compatible TTS provider available")
    except Exception:
        if text.error is None:
            on_finish(None)
        raise
    finally:
        if not committed:
            await text.close()
