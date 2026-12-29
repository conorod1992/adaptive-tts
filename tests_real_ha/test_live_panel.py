"""Check the panel against Home Assistant's actual frontend and WebSocket API."""

import json
import time

from homeassistant.setup import async_setup_component
from playwright.async_api import async_playwright, expect

from custom_components.adaptive_tts.const import CONF_BACKUP, CONF_ROUTING_RULES
from custom_components.adaptive_tts.settings import speech_settings
from tests_real_ha.providers import BACKUP, PRIMARY
from tests_real_ha.test_voice_lifecycle import get, speak


async def test_live_panel(hass, wrapper, hass_client, hass_access_token):
    """Warm and cold loads should have native labels and save to the correct entry."""
    entry, sources = wrapper
    for component in ("brands", "labs", "persistent_notification"):
        assert await async_setup_component(hass, component, {})
    if "onboarding" in hass.data:
        hass.data["onboarding"].onboarded = True
    hass.states.async_set("input_boolean.night", "off", {"friendly_name": "Night mode"})
    client = await hass_client()
    origin = str(client.make_url("/")).rstrip("/")
    url = f"{origin}/adaptive-tts?config_entry={entry.entry_id}"
    credentials = json.dumps(
        {
            "access_token": hass_access_token,
            "expires_in": 1800,
            "expires": int((time.time() + 1800) * 1000),
            "hassUrl": origin,
            "clientId": origin + "/",
            "token_type": "Bearer",
        }
    )

    async with async_playwright() as api:
        browser = await api.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 920})
            await page.add_init_script(
                f"if (location.origin === {json.dumps(origin)}) "
                f"localStorage.setItem('hassTokens', {json.dumps(credentials)});"
            )
            await page.goto(url)
            panel = page.locator("adaptive-tts-root-panel")
            condition = panel.get_by_role("button", name="Add condition", exact=True)
            await expect(condition).to_be_visible(timeout=20000)
            for name in ("First", "Second"):
                await panel.locator(".rule-name").fill(name)
                await panel.locator("#save-rules").click()
                await expect(panel.locator("#routing-status")).to_have_text(
                    "Routing rules saved."
                )
                assert entry.options[CONF_ROUTING_RULES][0]["name"] == name
            await panel.locator("#providers summary").click()
            await panel.locator("#backup").select_option(BACKUP)
            await panel.locator("#backup-voice").select_option("other")
            await panel.locator("#audio-timeout").fill("8")
            await panel.locator('#select-languages input[value="en-US"]').check()
            await panel.locator("#save-rules").click()
            await expect(panel.locator("#routing-status")).to_have_text(
                "Routing rules saved."
            )
            await expect(panel.locator("#engine option")).to_have_count(
                3, timeout=15000
            )
            assert entry.options[CONF_BACKUP] == BACKUP
            assert entry.options[CONF_ROUTING_RULES][0]["name"] == "Second"
            assert speech_settings(entry)["backup_voices"] == {"en-US": "other"}
            assert speech_settings(entry)["select_languages"] == ["en-US"]
            await panel.locator("#simulator summary").click()
            await panel.locator("#simulate").click()
            await expect(panel.locator("#sim-result")).to_contain_text(
                "Conditions did not match"
            )
            await expect(panel.locator("#sim-result")).to_contain_text("other")
            assert not sources[PRIMARY].calls and not sources[BACKUP].calls
            sources[PRIMARY].rejected.add("default")
            assert await speak(hass, get(hass, entry)) == b"other"
            await expect(panel.locator("#last-error")).to_contain_text(
                "Recovered with tts.local"
            )
            sources[PRIMARY].rejected.clear()
            await page.set_viewport_size({"width": 375, "height": 780})
            await page.reload()
            await expect(condition).to_be_visible(timeout=20000)
            await expect(panel.locator(".rule-name")).to_have_value("Second")
            await expect(panel.locator("#backup")).to_have_value(BACKUP)
            await expect(panel.locator("#audio-timeout")).to_have_value("8")
            await expect(panel.locator("#backup-voice")).to_have_value("other")
            await panel.locator("#expires-in").fill("300")
            await panel.locator("#override-voice").select_option("soft")
            await panel.locator("#set-override").click()
            await expect(panel.locator("#pending")).to_contain_text("Until")
            await panel.locator("#simulator summary").click()
            await panel.locator("#simulate").click()
            await expect(panel.locator("#sim-result")).to_contain_text("Next request")
            assert get(hass, entry).next_voice_override.voice == "soft"
            await panel.locator(".test-conditions").click()
            await expect(panel.locator(".test-condition-result")).to_have_text(
                "Does not match now."
            )
            await panel.locator("button#menu").click()
            await expect(page.locator("ha-sidebar")).to_be_in_viewport()
        finally:
            await browser.close()
