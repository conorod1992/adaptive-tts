"""Exercise the actual Assist pipeline from conversation through cached TTS."""

from unittest.mock import patch

from homeassistant.components import assist_pipeline, conversation, tts
from homeassistant.helpers import intent
from homeassistant.setup import async_setup_component

from custom_components.adaptive_tts.const import DATA_ENTITIES, DOMAIN
from tests_real_ha.providers import PRIMARY


async def test_override_during_conversation_applies_to_that_reply(
    hass, wrapper, hass_ws_client
):
    """The conversation calls an action after Assist has prepared the TTS stream."""
    entry, providers = wrapper
    entity = hass.data[DOMAIN][DATA_ENTITIES][entry.entry_id]
    assert await async_setup_component(hass, "conversation", {})
    await hass.async_block_till_done()
    pipeline = assist_pipeline.async_get_pipeline(hass)
    await assist_pipeline.async_update_pipeline(
        hass,
        pipeline,
        tts_engine=entity.entity_id,
        tts_language="en-US",
        tts_voice="other",
    )
    client = await hass_ws_client(hass)

    async def talk(**kwargs):
        if kwargs["text"] == "Whisper":
            await hass.services.async_call(
                DOMAIN,
                "set_voice_override",
                {"entity_id": entity.entity_id, "voice": "soft", "language": "en-US"},
                blocking=True,
            )
        response = intent.IntentResponse(language="en")
        response.async_set_speech("Same response for each turn. " * 10)
        return conversation.ConversationResult(
            response=response, conversation_id=kwargs["conversation_id"]
        )

    async def turn(text):
        await client.send_json_auto_id(
            {
                "type": "assist_pipeline/run",
                "start_stage": "intent",
                "end_stage": "tts",
                "pipeline": pipeline.id,
                "input": {"text": text},
            }
        )
        result = await client.receive_json()
        assert result["success"], result
        output = None
        while True:
            event = (await client.receive_json())["event"]
            assert event["type"] != "error", event
            if event["type"] == "tts-end":
                output = event["data"]["tts_output"]
            if event["type"] == "run-end":
                break
        assert output
        _, audio = await tts.async_get_media_source_audio(
            hass, output["media_id"].removeprefix("media-source://tts/")
        )
        return audio

    with patch.object(conversation, "async_converse", side_effect=talk):
        assert await turn("Normal") == b"other"
        assert await turn("Whisper") == b"soft"
        assert await turn("Normal") == b"other"
    assert len(providers[PRIMARY].calls) == 2
    assert entity.next_voice_override is None
