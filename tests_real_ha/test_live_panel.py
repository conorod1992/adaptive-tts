"""Check the panel against Home Assistant's actual frontend and WebSocket API."""

import json
import time

from homeassistant.setup import async_setup_component
from playwright.async_api import async_playwright, expect

from custom_components.adaptive_tts.const import CONF_BACKUP, CONF_ROUTING_RULES
from tests_real_ha.providers import BACKUP


async def test_live_panel(hass, wrapper, hass_client, hass_access_token):
    """Warm and cold loads should have native labels and save to the correct entry."""
    entry, _ = wrapper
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
            await panel.locator("summary").click()
            await panel.locator("#backup").select_option(BACKUP)
            await panel.locator("#save-rules").click()
            await expect(panel.locator("#routing-status")).to_have_text(
                "Routing rules saved."
            )
            await expect(panel.locator("#engine option")).to_have_count(
                3, timeout=15000
            )
            assert entry.options[CONF_BACKUP] == BACKUP
            assert entry.options[CONF_ROUTING_RULES][0]["name"] == "Second"
            await page.set_viewport_size({"width": 375, "height": 780})
            await page.reload()
            await expect(condition).to_be_visible(timeout=20000)
            await expect(panel.locator(".rule-name")).to_have_value("Second")
            await expect(panel.locator("#backup")).to_have_value(BACKUP)
            await panel.locator(".test-conditions").click()
            await expect(panel.locator(".test-condition-result")).to_have_text(
                "Does not match now."
            )
            await panel.locator("button#menu").click()
            await expect(page.locator("ha-sidebar")).to_be_in_viewport()
        finally:
            await browser.close()
