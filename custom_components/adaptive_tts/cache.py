"""Keep a degraded result private to the callers already playing its stream.

Core 2026.8 through 2027.1 indexes a TTSCache *before* invoking the entity.
It has no entity API for declining a cache write after a successful retry.
Keep this version-dependent code separate from synthesis. Never patch the
manager, clear its indexes, or guess a cache key from the user's message.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from pathlib import Path

from homeassistant.components import tts
from homeassistant.core import HomeAssistant, callback

from .const import CACHE_POLICY_OPTION
from .policy import PreparedPolicy

_LOGGER = logging.getLogger(__name__)


@callback
def in_flight_result(hass: HomeAssistant, policy: PreparedPolicy | None):
    """Remember this request even if Core later evicts its proxy URL."""
    if policy is None or policy.catalog is None:
        # Assist streams and previews already have private, memory-only keys.
        return None
    manager = hass.data.get(tts.DATA_TTS_MANAGER)
    if not manager:
        return None
    # Usually the newest stream. Match the exact policy object copied by Core,
    # never the message, key contents, provider ID or another speaker.
    return next(
        (
            stream
            for stream in reversed(getattr(manager, "token_to_stream", {}).values())
            if stream.options.get(CACHE_POLICY_OPTION) is policy
        ),
        None,
    )


@callback
def isolate_result(hass: HomeAssistant, stream) -> None:
    """Detach a degraded result without breaking existing stream consumers."""
    if stream is None:
        return
    manager = hass.data.get(tts.DATA_TTS_MANAGER)
    loader = asyncio.current_task()
    future = getattr(stream, "_result_cache", None)
    if not manager or not loader or future is None:
        return

    @callback
    def detach(result):
        if result.cancelled() or result.exception():
            return
        cache = result.result()
        key = cache.cache_key
        if manager.mem_cache.get(key) is cache:
            del manager.mem_cache[key]
        # Even if the memory cache was cleared mid-request, Core's late write
        # or error cleanup must not replace or evict a newer healthy result.
        temporary = secrets.token_hex(20) + key[40:]
        cache.cache_key = temporary
        if not stream.use_file_cache:
            return

        filename = f"{temporary}.{cache.extension}".lower()
        pending = getattr(manager, "_files_pending_removal", None)
        if pending is not None:
            # Core skips persistence of names reserved for removal.
            pending.add(filename)

        @callback
        def finished(_task):
            if pending is not None:
                pending.discard(filename)
            # Older versions lack the write guard. Retire only the private
            # result once Core's loader has finished saving it.
            if manager.file_cache.get(temporary) == filename:
                del manager.file_cache[temporary]
                path = Path(manager.cache_dir) / filename
                if path.name == filename:
                    hass.async_create_task(_remove_temporary(hass, path))

        loader.add_done_callback(finished)

    if future.done():
        detach(future)
    else:
        # An eager loader may precede ResultStream.set_result(). Retain the
        # loader task here, since a future callback has no current task.
        future.add_done_callback(detach)


async def _remove_temporary(hass, path):
    try:
        await hass.async_add_executor_job(path.unlink, True)
    except OSError:
        _LOGGER.warning("Unable to retire a temporary Adaptive TTS cache file")
