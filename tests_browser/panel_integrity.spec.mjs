import { expect, test } from "@playwright/test";

async function open(page, options = {}) {
  await page.goto("/tests_browser/harness.html?config_entry=kitchen");
  await page.evaluate(() => customElements.whenDefined("adaptive-tts-root-panel").then(() => true));
  await page.evaluate((settings) => {
    const condition = { condition: "state", entity_id: "input_boolean.evening", state: "on" };
    const rule = {
      id: "evening",
      name: "Evening",
      language: "en-US",
      voice: settings.voice || "soft",
      enabled: true,
      conditions: [condition],
    };
    const engines = ["bedroom", "kitchen", "source", "local"].map((id, i) => ({
      engine_id: "tts." + id,
      name: id,
      is_adaptive: i < 2,
      config_entry_id: id,
      underlying_entity_id: "tts.source",
      default_language: "en-US",
      available: !settings.offline,
      primary_available: !settings.offline,
      supported_languages: ["en-US", "de-DE"],
      supported_options: ["voice", "speed", "style"],
      default_options: {},
      settings: {
        first_audio_timeout: 15,
        override_failure: "continue",
        use_voice_ids: false,
        backup_voices: {},
        select_languages: [],
      },
      voices_enumerated: !settings.manual,
      voices: settings.manual
        ? []
        : [
            { voice_id: "normal", name: "Normal" },
            { voice_id: "soft", name: "Whisper" },
          ],
      status: { reason: "Routing rule", rule: "Evening", voice: "soft", language: "en-US" },
    }));
    if (settings.cold) {
      engines[1].backup_entity_id = "tts.local";
      for (const engine of engines) {
        engine.supported_languages = [];
        engine.supported_options = [];
        engine.default_language = "";
      }
    }
    window.server = JSON.parse(sessionStorage.getItem("saved") || "null") || {
      "tts.kitchen": settings.empty ? [] : [rule],
      "tts.bedroom": [{ ...rule, name: "Bedroom", id: "bedroom" }],
    };
    window.engines = engines;
    window.calls = [];
    window.listeners = [];
    window.recover = () => {
      settings.offline = false;
      for (const [index, engine] of engines.entries()) {
        if (settings.cold)
          engines[index] = {
            ...engine,
            supported_options: ["voice", "speed", "style"],
            default_language: "en-US",
            supported_languages: ["en-US", "de-DE"],
          };
        engines[index].available = engines[index].primary_available = true;
      }
      panel.hass = { ...panel._hass, states: { "tts.source": { state: "idle" } } };
    };
    const panel = document.getElementById("panel");
    panel.hass = {
      language: "en",
      connection: {
        subscribeMessage: async (receive, request) => {
          const item = { receive, request, closed: false };
          window.listeners.push(item);
          return () => {
            item.closed = true;
          };
        },
      },
      loadFragmentTranslation: async (name) => window.calls.push({ type: "translation", name }),
      callService: async (domain, service, data) => window.calls.push({ type: service, ...data }),
      callWS: async (request) => {
        const { type, entity_id, engine_id } = request;
        window.calls.push(structuredClone(request));
        if (type === "adaptive_tts/info")
          return { engines: settings.none ? [] : structuredClone(engines), pipelines: [] };
        if (type === "adaptive_tts/routing_get") {
          if (entity_id === "tts.bedroom" && settings.holdSwitch)
            await new Promise((resolve) => (window.releaseSwitch = resolve));
          if (entity_id === "tts.bedroom" && settings.failSwitch) throw new Error("Cannot load Bedroom");
          return { rules: structuredClone(window.server[entity_id]) };
        }
        if (type === "adaptive_tts/engine") {
          if (request.language && settings.slow) await new Promise((resolve) => setTimeout(resolve, 300));
          if (settings.offline && request.language) throw new Error("Offline");
          return structuredClone(engines.find((item) => item.engine_id === engine_id));
        }
        if (type === "adaptive_tts/routing_save") {
          if (settings.hold) await new Promise((resolve) => (window.release = resolve));
          if (request.providers) {
            const meta = engines.find((item) => item.engine_id === entity_id);
            const { primary, backup, previous_primary, previous_backup } = request.providers;
            if (
              previous_primary !== meta.underlying_entity_id ||
              previous_backup !== (meta.backup_entity_id ?? null)
            )
              throw new Error("Providers changed elsewhere.");
            meta.underlying_entity_id = primary;
            meta.backup_entity_id = backup;
          }
          window.server[entity_id] = structuredClone(request.rules);
          sessionStorage.setItem("saved", JSON.stringify(window.server));
          const current = engines.find((item) => item.engine_id === entity_id);
          if (JSON.stringify(request.base_settings) !== JSON.stringify(current.settings))
            throw new Error("Speech settings changed elsewhere.");
          current.settings = structuredClone(request.settings);
          return { saved: true, rules: structuredClone(request.rules), settings: current.settings };
        }
        if (type === "adaptive_tts/retry_primary") return {};
        if (type === "adaptive_tts/simulate") {
          return {
            selection: {
              provider: "tts.source",
              reason: "Persistent override",
              voice: request.override_voice,
              voice_name: "Rachel",
            },
            backup: { provider: "tts.local", reason: "Backup provider" },
            rules: [{ name: "Evening", reason: "Manual override takes priority" }],
          };
        }
        if (type === "adaptive_tts/generate") {
          await new Promise((resolve) => (window.release = resolve));
          return { url: "invalid" };
        }
        throw new Error("Unexpected request " + type);
      },
    };
  }, options);
  if (!options.none) {
    await expect(page.locator("#routing-engine")).toHaveValue("tts.kitchen");
    await expect(page.locator("#routing-status")).toHaveText("Rules loaded.");
  }
}

async function save(page) {
  await page.locator("#save-rules").click();
  await expect(page.locator("#routing-status")).toHaveText("Changes saved.");
}

test("Configure targets the right entry and two successive saves survive a full reload", async ({ page }) => {
  await open(page);
  await expect(page.locator("#reason")).toContainText("Evening");
  await expect(page.locator("#override-engine")).toHaveCount(0);
  await expect(page.locator("#engine option[value='tts.bedroom']")).toHaveCount(0);
  expect(await page.evaluate(() => window.calls[0])).toEqual({ type: "translation", name: "config" });
  await page.locator(".rule-name").fill("First");
  await save(page);
  await page.locator(".rule-name").fill("Second");
  await page.locator(".rule-voice").selectOption("normal");
  await page.locator(".match-language").fill("en");
  await page.locator(".style").fill("soft");
  await page.locator(".speed").fill("0.8");
  await page.locator(".respect-voice").check();
  await save(page);
  const saves = await page.evaluate(() =>
    window.calls.filter((item) => item.type === "adaptive_tts/routing_save"),
  );
  expect(saves).toHaveLength(2);
  expect(saves[1].base_rules).toEqual(saves[0].rules);
  expect(saves[1].rules[0]).toMatchObject({
    name: "Second",
    voice: "normal",
    match_language: "en",
    speed: 0.8,
    style: "soft",
    respect_voice: true,
  });
  await open(page);
  await expect(page.locator(".rule-name")).toHaveValue("Second");
  await expect(page.locator(".rule-voice")).toHaveValue("normal");
  await expect(page.locator(".rule-language option:checked")).toContainText("English");
  await page.locator(".rule-language").selectOption("de-DE");
  await expect(page.locator(".match-language")).toHaveValue("en");
});

test("in-flight edits stay dirty and save against the acknowledged revision", async ({ page }) => {
  await open(page, { hold: true });
  await page.locator(".rule-name").fill("Submitted");
  await page.locator("#save-rules").click();
  await expect(page.locator("#routing-engine")).toBeDisabled();
  await page.locator(".rule-name").fill("Still editing");
  await page.evaluate(() => window.release());
  await expect(page.locator("#routing-status")).toContainText("still unsaved");
  await expect(page.locator(".rule-name")).toHaveValue("Still editing");
  await page.locator("#save-rules").click();
  await page.evaluate(() => window.release());
  await expect(page.locator("#routing-status")).toHaveText("Changes saved.");
  expect(await page.evaluate(() => window.server["tts.kitchen"][0].name)).toBe("Still editing");
});

test("a failed switch cannot save the previous rules into another entry", async ({ page }) => {
  await open(page, { failSwitch: true });
  await page.locator("#routing-engine").selectOption("tts.bedroom");
  await expect(page.locator("#routing-status")).toContainText("Cannot load Bedroom");
  await expect(page.locator(".rule")).toHaveCount(0);
  await expect(page.locator("#save-rules")).toBeDisabled();
  await page.evaluate(() => document.getElementById("panel")._save());
  expect(await page.evaluate(() => window.server["tts.bedroom"][0].name)).toBe("Bedroom");
});

test("add remains available from empty state and delayed catalogues cannot duplicate cards", async ({
  page,
}) => {
  await open(page, { empty: true, slow: true });
  const add = page.locator("#add-rule");
  for (let i = 0; i < 3; i++) await add.click();
  await page.evaluate(() => {
    const root = document.getElementById("panel").shadowRoot;
    for (let i = 0; i < 5; i++) root.querySelector(".move-down").click();
  });
  await expect(page.locator("select.rule-voice")).toHaveCount(3);
  await expect(page.locator(".rule")).toHaveCount(3);
  await expect(add).toBeVisible();
  expect(await page.locator(".rule-name").evaluateAll((nodes) => nodes.map((node) => node.value))).toEqual([
    "Routing rule 2",
    "Routing rule 1",
    "Routing rule 3",
  ]);
  await page.locator(".collapse").first().click();
  await expect(page.locator(".rule-body").first()).toBeHidden();
});

for (const mode of ["missing", "offline", "manual"]) {
  test(mode + " catalogue preserves saved IDs and allows disabling", async ({ page }) => {
    await open(page, { voice: "lost", offline: mode === "offline", manual: mode === "manual" });
    await expect(page.locator(".rule-voice")).toHaveValue("lost");
    if (mode === "manual") await page.locator("input.rule-voice").fill("opaque-123");
    if (mode === "missing") await expect(page.locator(".rule .warn")).toContainText("unavailable");
    await page.locator(".rule-enabled").uncheck();
    await save(page);
    const rule = await page.evaluate(() => window.server["tts.kitchen"][0]);
    expect(rule).toMatchObject({ voice: mode === "manual" ? "opaque-123" : "lost", enabled: false });
  });
}

test("copy appends independent rules and protects unsaved mobile navigation", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 760 });
  await open(page);
  await page.locator("#copy").click();
  await expect(page.locator(".rule-name").last()).toHaveValue("Bedroom");
  page.once("dialog", (dialog) => dialog.dismiss());
  await page.locator("#back").click();
  await expect(page.locator(".rule")).toHaveCount(2);
  await expect(page.locator("#menu")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await save(page);
  const server = await page.evaluate(() => window.server);
  expect(server["tts.kitchen"][1].id).not.toBe(server["tts.bedroom"][0].id);
});

test("editing a pending preview restores Generate and drops stale audio", async ({ page }) => {
  await open(page);
  await page.locator("#generate").click();
  await expect(page.locator("#generate")).toBeDisabled();
  await page.locator("#message").fill("Edited");
  await expect(page.locator("#generate")).toBeEnabled();
  await page.evaluate(() => window.release());
  await expect(page.locator("#result")).toBeHidden();
  await expect(page.locator("#generate")).toBeEnabled();
});

test("timed overrides, scoped clear and provider changes use the selected entry", async ({ page }) => {
  await open(page);
  await page.locator("#override-duration").selectOption("until");
  await page.locator("#override-until").fill("2099-01-01T07:00");
  await page.locator("#set-override").click();
  await page.locator("#override-scope").selectOption("next_request");
  await page.locator("#clear-override").click();
  await page.locator("#providers summary").click();
  await page.locator("#backup").selectOption("tts.local");
  await save(page);
  const calls = await page.evaluate(() => window.calls);
  expect(calls.find((c) => c.type === "set_voice_override")).toMatchObject({
    entity_id: "tts.kitchen",
    duration: "until",
    until: expect.stringMatching(/^209[89]-/),
  });
  expect(calls.find((c) => c.type === "clear_voice_override")).toMatchObject({
    entity_id: "tts.kitchen",
    scope: "next_request",
  });
  expect(calls.find((c) => c.type === "adaptive_tts/routing_save").providers).toMatchObject({
    primary: "tts.source",
    backup: "tts.local",
  });
});

test("an empty installation stays loaded during unrelated state updates", async ({ page }) => {
  await open(page, { none: true });
  await expect(page.locator("#routing-status")).toContainText("Create an Adaptive");
  const count = await page.evaluate(async () => {
    const panel = document.getElementById("panel");
    for (let i = 0; i < 5; i++) {
      panel.hass = { ...panel._hass, states: {} };
      await Promise.resolve();
    }
    return window.calls.filter((c) => c.type === "adaptive_tts/info").length;
  });
  expect(count).toBe(1);
});

test("a late entity response cannot overwrite the latest selection", async ({ page }) => {
  await open(page, { holdSwitch: true });
  await page.locator("#routing-engine").selectOption("tts.bedroom");
  await page.locator("#routing-engine").selectOption("tts.kitchen");
  await expect(page.locator(".rule-name")).toHaveValue("Evening");
  await page.evaluate(() => window.releaseSwitch());
  await expect(page.locator("#routing-engine")).toHaveValue("tts.kitchen");
  await page.locator(".rule-name").fill("Kitchen only");
  await save(page);
  expect(await page.evaluate(() => window.server["tts.bedroom"][0].name)).toBe("Bedroom");
});

test("primary changes preserve rules and limit the preview to the selected providers", async ({ page }) => {
  await open(page);
  await page.locator("#providers summary").click();
  await page.locator("#primary").selectOption("tts.local");
  await page.locator("#backup").selectOption("tts.source");
  page.once("dialog", (dialog) => dialog.accept());
  await save(page);
  await expect(page.locator("#engine option")).toHaveText([
    "Adaptive routing",
    "Primary provider directly",
    "Backup provider directly",
  ]);
  await page.locator("#engine").selectOption("tts.source");
  await expect(page.locator("#override-engine")).toHaveCount(0);
  await page.locator("#set-override").click();
  await expect(page.locator("#override-success")).toContainText("for the next TTS request");
  const calls = await page.evaluate(() => window.calls);
  expect(calls.find((c) => c.type === "set_voice_override").entity_id).toBe("tts.kitchen");
  const request = calls.find((c) => c.type === "adaptive_tts/routing_save");
  expect(request.config_entry_id).toBe("kitchen");
  expect(request.rules).toEqual(request.base_rules);
  expect(request.providers).toEqual({
    primary: "tts.local",
    backup: "tts.source",
    previous_primary: "tts.source",
    previous_backup: null,
  });
});

test("a metadata refresh cannot silently revert a provider changed in another tab", async ({ page }) => {
  await open(page);
  await page.locator(".rule-name").fill("My changes");
  await page.evaluate(async () => {
    window.engines[1].underlying_entity_id = "tts.local";
    await document.getElementById("panel")._refreshMetadata();
  });
  await expect(page.locator("#routing-status")).toContainText("Providers changed elsewhere");
  await page.locator("#save-rules").click();
  await expect(page.locator("#routing-status")).toContainText("Providers changed elsewhere");
  await expect(page.locator(".rule-name")).toHaveValue("My changes");
  expect(await page.evaluate(() => window.engines[1].underlying_entity_id)).toBe("tts.local");
});

test("a new rule defaults to the language family of its output voice", async ({ page }) => {
  await open(page, { empty: true });
  await page.locator("#add-rule").click();
  await expect(page.locator(".match-language")).toHaveValue("en");
  await page.locator(".rule-language").selectOption("de-DE");
  await expect(page.locator(".match-language")).toHaveValue("de");
  await page.locator(".match-language").fill("");
  await page.locator(".rule-language").selectOption("en-US");
  await expect(page.locator(".match-language")).toHaveValue("");
});

test("leaving via an external Home Assistant link prompts before losing a draft", async ({ page }) => {
  await open(page);
  await page.locator(".rule-name").fill("Keep this");
  await page.evaluate(() => {
    const link = document.createElement("a");
    link.href = "/config";
    link.textContent = "Settings";
    document.body.prepend(link);
  });
  page.once("dialog", (dialog) => dialog.dismiss());
  await page.getByRole("link", { name: "Settings" }).click();
  await expect(page.locator(".rule-name")).toHaveValue("Keep this");
  await expect(page).toHaveURL(/config_entry=kitchen/);
});

test("settings save twice, track backup languages and preserve the prior provider draft", async ({
  page,
}) => {
  await open(page);
  await page.locator("#providers summary").click();
  await page.locator("#backup").selectOption("tts.local");
  await page.locator("#backup-voice").selectOption("soft");
  await page.locator("#backup-language").selectOption("de-DE");
  await page.locator("#backup-voice").selectOption("normal");
  await page.locator("#backup").selectOption("");
  await expect(page.locator("#backup-settings")).toBeHidden();
  await page.locator("#backup").selectOption("tts.local");
  await expect(page.locator("#backup-voice")).toHaveValue("normal");
  await page.locator("#override-failure").selectOption("require_voice");
  await page.locator("#voice-ids").check();
  await page.locator('#select-languages input[value="de-DE"]').check();
  await page.locator("#audio-timeout").fill("0");
  await page.locator("#save-rules").click();
  await expect(page.locator("#routing-status")).toContainText("1 to 120");
  await page.locator("#audio-timeout").fill("7");
  await save(page);
  await expect(page.locator("#engine option")).toHaveCount(3);
  await page.locator("#backup-language").selectOption("en-US");
  await expect(page.locator("#backup-voice")).toHaveValue("soft");
  await page.locator("#backup-voice").selectOption("");
  await save(page);
  const saves = await page.evaluate(() => window.calls.filter((c) => c.type === "adaptive_tts/routing_save"));
  expect(saves).toHaveLength(2);
  expect(saves[0].settings).toEqual({
    first_audio_timeout: 7,
    override_failure: "require_voice",
    use_voice_ids: true,
    select_languages: ["de-DE"],
    backup_voices: { "en-US": "soft", "de-DE": "normal" },
  });
  expect(saves[1].base_settings).toEqual(saves[0].settings);
  expect(saves[1].settings.backup_voices).toEqual({ "de-DE": "normal" });
});

for (const dirty of [false, true]) {
  test(
    "cold start restores language choices " + (dirty ? "with a draft" : "without a draft"),
    async ({ page }) => {
      await open(page, { cold: true, offline: true });
      await page.locator("#providers summary").click();
      await expect(page.locator("#backup-language option")).toHaveCount(0);
      if (dirty) await page.locator(".rule-name").fill("Unsaved");
      await page.evaluate(() => window.recover());
      await expect(page.locator("select.rule-voice")).toHaveValue("soft");
      await expect.soft(page.locator("#backup-language option")).toHaveCount(2, { timeout: 1500 });
      await expect.soft(page.locator("#sim-language option")).toHaveCount(2, { timeout: 1500 });
      await expect
        .soft(page.locator('.rule-language option[value="de-DE"]'))
        .toHaveCount(1, { timeout: 1500 });
      await expect(page.locator(".rule .speed")).toBeVisible();
      await expect(page.locator(".rule .style")).toBeVisible();
      await expect(page.locator("#backup-voice")).toBeVisible();
      if (dirty) {
        await expect(page.locator(".rule-name")).toHaveValue("Unsaved");
        await save(page);
        expect(await page.evaluate(() => window.server["tts.kitchen"][0].name)).toBe("Unsaved");
      }
    },
  );
}

test("voice recovery replaces only the manual field and preserves unsaved edits", async ({ page }) => {
  await open(page, { offline: true });
  await page.locator(".rule-name").fill("Draft");
  await page.locator("input.rule-voice").fill("custom-voice");
  const editor = await page.locator("ha-selector").elementHandle();
  await page.evaluate(() => window.recover());
  await expect(page.locator("select.rule-voice")).toHaveValue("custom-voice");
  await expect(page.locator(".rule-voice option:checked")).toContainText("unavailable");
  await expect(page.locator(".rule-name")).toHaveValue("Draft");
  expect(await editor.evaluate((field) => field.isConnected)).toBe(true);
  await save(page);
  expect(await page.evaluate(() => window.server["tts.kitchen"][0].voice)).toBe("custom-voice");
});

test("status updates without a sensor, expires and unsubscribes on entity switch", async ({ page }) => {
  await open(page);
  const request = await page.evaluate(() => {
    window.listeners[0].receive({
      reason: "Backup provider",
      voice: "piper-id",
      voice_name: "Piper",
      backup_since: "2026-01-01T10:00:00Z",
      retry_at: { primary: "2026-01-01T10:03:00Z" },
      next_request: { voice: "soft", language: "en-US", until: "2030-01-01T10:00:00Z" },
      last_error: {
        reason: "First audio timed out",
        time: "2026-01-01T10:00:00Z",
        provider: "tts.source",
        recovery: "Backup provider",
        recovered_by: "tts.local",
      },
    });
    return window.listeners[0].request;
  });
  expect(request).toEqual({ type: "adaptive_tts/subscribe_status", entity_id: "tts.kitchen" });
  await expect(page.locator("#active-voice")).toHaveText("Piper");
  await expect(page.locator("#failover")).toContainText("Using backup since");
  await page.locator("#retry-primary").click();
  expect(await page.evaluate(() => window.calls.at(-1).type)).toBe("adaptive_tts/retry_primary");
  await expect(page.locator("#last-error")).toContainText("First audio timed out");
  await expect(page.locator("#last-error")).toContainText("Recovered with tts.local");
  await expect(page.locator("#pending")).toContainText("Until");
  await page.evaluate(() =>
    window.listeners[0].receive({
      reason: "Provider default",
      last_backup_at: "2026-01-01T10:00:00Z",
      recovery_pending: true,
      retry_at: { "short:rule:night": "2026-01-01T10:03:00Z" },
      retry_labels: { "short:rule:night": "Night (short messages)" },
    }),
  );
  await expect(page.locator("#failover")).toContainText(
    "Night (short messages)",
  );
  await expect(page.locator("#failover")).toContainText("Last used backup");
  await expect(page.locator("#failover")).not.toContainText(
    "Using backup since",
  );
  await expect(page.locator("#retry-primary")).toHaveText("Retry now");
  await page.locator("#routing-engine").selectOption("tts.bedroom");
  await expect(page.locator(".rule-name")).toHaveValue("Bedroom");
  expect(
    await page.evaluate(() => {
      window.listeners[0].receive({ voice: "late" });
      return window.listeners.map((item) => item.closed);
    }),
  ).toEqual([true, false]);
  await expect(page.locator("#active-voice")).toContainText("soft");
  await expect(page.locator("#last-error")).toBeEmpty();
});

test("check voice uses the saved entity without speech or service calls", async ({ page }) => {
  await open(page);
  await page.locator("#simulator summary").click();
  await page.locator("#sim-language").selectOption("de-DE");
  await page.locator("#sim-requested").fill("normal");
  await page.locator("#sim-override").selectOption("custom");
  await page.locator("#sim-voice").fill("soft");
  await page.locator("#simulate").click();
  await expect(page.locator("#sim-result")).toContainText("Manual override takes priority");
  await expect(page.locator("#sim-result")).toContainText("tts.local");
  await expect(page.locator("#sim-result")).toContainText("Rachel");
  const calls = await page.evaluate(() => window.calls);
  expect(calls.find((item) => item.type === "adaptive_tts/simulate")).toMatchObject({
    entity_id: "tts.kitchen",
    language: "de-DE",
    requested_voice: "normal",
    override: "custom",
    override_voice: "soft",
    override_language: "en-US",
  });
  expect(calls.some((item) => ["adaptive_tts/generate", "set_voice_override"].includes(item.type))).toBe(
    false,
  );
  await page.locator("#sim-override").selectOption("none");
  await expect(page.locator("#sim-result")).toBeEmpty();
});

test("expiry only applies to the next request and rejects invalid seconds", async ({ page }) => {
  await open(page);
  await page.locator("#expires-in").fill("86401");
  await page.locator("#set-override").click();
  await expect(page.locator("#override-error")).toContainText("86400");
  await page.locator("#expires-in").fill("30");
  await page.locator("#set-override").click();
  await page.locator("#override-duration").selectOption("until_changed");
  await expect(page.locator("#expires-in")).toBeHidden();
  await page.locator("#set-override").click();
  const calls = await page.evaluate(() => window.calls.filter((item) => item.type === "set_voice_override"));
  expect(calls).toHaveLength(2);
  expect(calls[0]).toMatchObject({ duration: "next_request", expires_in: 30 });
  expect(calls[1]).not.toHaveProperty("expires_in");
});

test("duplicating copies conditions independently and warns about disabled conditions", async ({ page }) => {
  await open(page);
  await page.locator(".duplicate-rule").click();
  await expect(page.locator(".rule-name").last()).toHaveValue("Evening (copy)");
  await page
    .locator("ha-selector")
    .last()
    .evaluate((field) => {
      field.value[0].enabled = false;
      field.dispatchEvent(new CustomEvent("value-changed", { detail: { value: field.value } }));
    });
  await expect(page.locator(".always-on").last()).toBeVisible();
  await expect(page.locator(".always-on").first()).toBeHidden();
  await page.locator(".rule-enabled").last().uncheck();
  await expect(page.locator(".always-on").last()).toBeHidden();
  await save(page);
  const rules = await page.evaluate(() => window.server["tts.kitchen"]);
  expect(rules[0].id).not.toEqual(rules[1].id);
  expect(rules[1].conditions[0].enabled).toBe(false);
  expect(rules[0].conditions[0]).not.toHaveProperty("enabled");
});

test("new rules never reuse another live rule's name after deletion", async ({ page }) => {
  await open(page, { empty: true });
  for (let i = 0; i < 4; i++) await page.locator("#add-rule").click();
  await page.locator(".delete-rule").nth(1).click();
  await page.locator("#add-rule").click();
  const names = await page.locator(".rule-name").evaluateAll((fields) => fields.map((item) => item.value));
  expect(new Set(names).size).toBe(4);
});

for (const width of [320, 375, 390]) {
  test("rule actions fit on one line per button at " + width + "px", async ({ page }) => {
    await page.setViewportSize({ width, height: 780 });
    await open(page);
    for (const selector of [".collapse", ".duplicate-rule", ".delete-rule"]) {
      const ok = await page.locator(selector).evaluate((button) => {
        const range = document.createRange();
        range.selectNodeContents(button);
        const box = button.getBoundingClientRect();
        const card = button.closest(".rule").getBoundingClientRect();
        return range.getClientRects().length === 1 && box.left >= card.left && box.right <= card.right;
      });
      expect(ok, selector).toBe(true);
    }
    await page.locator("#providers summary").click();
    await page.locator("#simulator summary").click();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}
