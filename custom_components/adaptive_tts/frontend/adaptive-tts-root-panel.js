import "./adaptive-tts-panel.js";

import { languageName, settingsFields, SpeechSettings } from "./adaptive-tts-settings.js";
import { simulatorFields, VoiceSimulator } from "./adaptive-tts-simulator.js";

async function loadConditionEditor(hass) {
  // A direct visit can precede both HA's configuration translations and
  // registration of ha-selector. Use HA's loader to import a native form.
  await hass.loadFragmentTranslation?.("config");
  if (customElements.get("ha-selector") || !window.loadCardHelpers) return;
  const helpers = await window.loadCardHelpers();
  const card = helpers.createCardElement({ type: "entities", entities: [] });
  await card.constructor.getConfigElement?.();
}

function newId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

class AdaptiveTtsRootPanel extends HTMLElement {
  _loadId = 0;
  _revision = 0;
  _newVoices = new WeakSet();
  _suggestedLanguages = new WeakSet();
  _rules = [];
  _collapsed = new Set();

  _el(id) {
    return this.shadowRoot.getElementById(id);
  }

  set hass(value) {
    this._hass = value;
    if (!this.isConnected || !this.shadowRoot) return;
    if (!this._loaded && !this._loading) void this._load();
    for (const selector of this.shadowRoot.querySelectorAll("ha-selector")) selector.hass = value;
    const tools = this.shadowRoot.querySelector("adaptive-tts-panel");
    if (tools) tools.hass = value;
    const state = value.states?.[this._engineMetadata?.status_entity];
    if (!this._watching && state?.attributes?.reason && state !== this._sensorState) {
      this._sensorState = state;
      this._renderStatus(state.attributes);
    }
    const availability = this._availability();
    if (this._entityId && this._available !== availability) {
      this._available = availability;
      void this._refreshMetadata(true);
    }
  }

  _availability() {
    // The wrapper may stay available via backup while the primary recovers.
    const { underlying_entity_id, backup_entity_id } = this._engineMetadata || {};
    return [this._entityId, underlying_entity_id, backup_entity_id]
      .map((id) =>
        !this._hass.states?.[id]
          ? "absent"
          : this._hass.states[id].state === "unavailable"
            ? "offline"
            : "ready",
      )
      .join("/");
  }

  _locationChanged = () => {
    const requested = new URLSearchParams(location.search).get("config_entry");
    if (
      this._saving ||
      location.pathname !== "/adaptive-tts" ||
      !requested ||
      !this._loaded ||
      !this._entityId ||
      requested === this._engineMetadata?.config_entry_id
    )
      return;
    if (this._confirmLeave()) void this._load();
  };

  _draftProviderConflict(info) {
    return (
      (this._dirty || this._saving) &&
      this._engineMetadata &&
      (info.underlying_entity_id !== this._engineMetadata.underlying_entity_id ||
        info.backup_entity_id !== this._engineMetadata.backup_entity_id)
    );
  }

  _warnUnload = (event) => {
    if (!this._dirty) return;
    event.preventDefault();
    event.returnValue = "";
  };

  _confirmLeave = () => !this._dirty || globalThis.confirm("Discard unsaved Adaptive TTS changes?");

  _navigate = (event) => {
    if (!this._dirty || !event.cancelable || event.hashChange || event.downloadRequest) return;
    if (event.destination.url === location.href) return;
    if (!this._confirmLeave()) event.preventDefault();
    else this._dirty = false;
  };

  _linkClick = (event) => {
    if (!this._dirty || event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey) return;
    const anchor = event.composedPath().find((node) => node.href && node.target !== "_blank");
    if (!anchor || anchor.href === location.href) return;
    if (this._confirmLeave()) this._dirty = false;
    else {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  };

  connectedCallback() {
    if (!this.shadowRoot) this._renderShell();
    window.addEventListener("beforeunload", this._warnUnload);
    window.addEventListener("location-changed", this._locationChanged);
    window.addEventListener("click", this._linkClick, true);
    window.navigation?.addEventListener("navigate", this._navigate);
    if (this._hass && !this._loaded && !this._loading) void this._load();
    else if (this._entityId) void this._watchStatus();
  }

  disconnectedCallback() {
    this._stopWatching();
    window.removeEventListener("beforeunload", this._warnUnload);
    window.removeEventListener("location-changed", this._locationChanged);
    window.removeEventListener("click", this._linkClick, true);
    window.navigation?.removeEventListener("navigate", this._navigate);
  }

  _renderShell() {
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          color: var(--primary-text-color);
          --routing-surface: color-mix(in srgb, var(--card-background-color) 94%, var(--primary-color) 6%);
          --routing-border: color-mix(in srgb, var(--divider-color) 72%, var(--primary-color) 28%);
          --routing-accent-soft: color-mix(in srgb, var(--primary-color) 10%, transparent);
        }
        .routing-page { max-width: 1040px; margin: 0 auto; padding: 24px 24px 0; }
        ha-card { overflow: hidden; }
        .routing-shell { padding: 28px; }
        h2 { margin: 0; font-size: 24px; line-height: 1.25; font-weight: 600; }
        h3 { margin: 0; font-size: 17px; font-weight: 600; }
        p { line-height: 1.5; }
        .intro, .help { color: var(--secondary-text-color); }
        .intro { max-width: 760px; margin: 8px 0 0; }
        .help { font-size: 13px; line-height: 1.45; margin: 6px 0 0; }
        label.field { display: flex; flex-direction: column; gap: 7px; font-size: 13px; color: var(--secondary-text-color); }
        .field-label { color: var(--primary-text-color); font-weight: 500; }
        select, input[type="text"], input[type="number"] {
          box-sizing: border-box; width: 100%; min-height: 42px; padding: 10px 12px;
          color: var(--primary-text-color); background: var(--card-background-color);
          border: 1px solid var(--divider-color); border-radius: 8px; font: inherit;
          transition: border-color .15s ease, box-shadow .15s ease;
        }
        select:focus, input[type="text"]:focus, input[type="number"]:focus {
          outline: none; border-color: var(--primary-color);
          box-shadow: 0 0 0 2px var(--routing-accent-soft);
        }
        button {
          min-height: 40px; border: 0; border-radius: 8px; padding: 10px 16px;
          cursor: pointer; color: var(--text-primary-color); background: var(--primary-color);
          font: inherit; font-weight: 500; transition: opacity .15s ease, background .15s ease;
        }
        button.secondary {
          color: var(--primary-text-color); background: var(--card-background-color);
          border: 1px solid var(--divider-color);
        }
        button.secondary:hover:not([disabled]) { background: var(--secondary-background-color); }
        button.danger { color: var(--error-color); }
        button.icon { min-width: 40px; padding: 8px 11px; font-size: 16px; }
        button[disabled] { opacity: .45; cursor: default; }
        #add-rule { white-space: nowrap; }
        .rules { display: grid; gap: 18px; margin-top: 22px; }
        .rule {
          overflow: hidden; border: 1px solid var(--divider-color); border-radius: 14px;
          background: var(--card-background-color); box-shadow: 0 1px 2px rgba(0, 0, 0, .08);
          transition: opacity .15s ease, border-color .15s ease;
        }
        .rule.disabled { opacity: .62; }
        .rule-head {
          display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 18px;
          align-items: start; padding: 18px 20px; background: var(--routing-surface);
          border-bottom: 1px solid var(--divider-color);
        }
        .rule-identity { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 14px; align-items: start; }
        .priority {
          display: inline-flex; align-items: center; justify-content: center; min-width: 74px;
          height: 28px; padding: 0 10px; border-radius: 999px; color: var(--primary-color);
          background: var(--routing-accent-soft); font-size: 12px; font-weight: 700;
        }
        .rule-head-actions { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; justify-content: flex-end; }
        .enabled {
          display: inline-flex; align-items: center; gap: 8px; min-height: 40px; padding: 0 11px;
          border: 1px solid var(--divider-color); border-radius: 8px; background: var(--card-background-color);
          font-size: 13px; font-weight: 500;
        }
        .enabled input { width: 16px; height: 16px; accent-color: var(--primary-color); }
        .rule-actions { display: flex; flex-wrap:wrap; gap: 6px; }
        .rule-body { display: grid; gap: 20px; padding: 20px; }
        .voice-section {
          display: grid; grid-template-columns: minmax(0, 1fr); align-content: start; gap: 16px;
          padding: 16px; border-radius: 10px; background: var(--secondary-background-color);
        }
        .section-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-bottom: 5px; }
        .conditions {
          padding: 17px; border: 1px solid var(--divider-color); border-radius: 10px;
          background: var(--card-background-color);
        }
        .condition-host {
          margin-top: 14px; padding: 12px; border-radius: 8px;
          background: var(--secondary-background-color);
        }
        .empty {
          margin-top: 22px; padding: 30px 22px; border: 1px dashed var(--divider-color);
          border-radius: 12px; color: var(--secondary-text-color); text-align: center;
          background: var(--secondary-background-color);
        }
        .routing-test-actions {
          display:flex; flex-wrap:wrap; gap:10px; align-items:center; margin-top: 14px; padding-top: 14px; border-top: 1px solid var(--divider-color);
        }
        .save-bar {
          display: flex; align-items: center; justify-content: space-between; gap: 14px;
          margin-top: 22px; padding-top: 18px; border-top: 1px solid var(--divider-color);
        }
        .status { font-size: 13px; color: var(--secondary-text-color); }
        .error { color: var(--error-color); white-space: pre-wrap; }
        .success { color: var(--success-color, var(--primary-color)); }
        @media (max-width: 760px) {
          .routing-page { padding: 12px 12px 0; }
          .save-bar { align-items: flex-start; flex-direction: column; }
        }
        @media (max-width: 480px) {
          .rule-identity { grid-template-columns: 1fr; }
          .priority { justify-self: start; }
          .rule-head-actions { width: 100%; gap: 6px; }
          .rule-head-actions .enabled { flex: 1 0 calc(100% - 92px); box-sizing: border-box; }
          .rule-head, .rule-body, .voice-section, .conditions { padding: 12px; }
          .condition-host { padding: 6px; }
          .rule-head { gap: 12px; }
          .active { gap: 12px; }
          .routing-shell h2 { font-size: 20px; }
          .rule-actions { display: contents; }
          .rule-actions button:not(.icon) { flex: 1 0 auto; padding-inline: 8px; }
        }
        :host { overflow-wrap: anywhere; container-type: inline-size; }
        .rule-actions { min-width: 0; }
        .rule-actions button { flex: 0 0 auto; overflow-wrap: normal; white-space: nowrap; }
        #select-languages { display:grid; gap:4px; max-height:190px; overflow:auto; margin:12px 0;
          grid-template-columns:repeat(auto-fill, minmax(min(225px,100%),1fr)); }
        #select-languages label { display:flex; gap:6px; align-items:center; min-height:32px; }
        #sim-result { white-space:pre-line; }
        #selection h3, #selection details + details { margin-top:20px; }
        [hidden] { display: none !important; }
        header { position:sticky; top:0; z-index:3; display:flex; align-items:center; gap:8px; padding: 6px 16px;
          color:var(--app-header-text-color, var(--primary-text-color));
          background:var(--app-header-background-color, var(--card-background-color));
          border-bottom:1px solid var(--divider-color); }
        header button { font-size:22px; background:transparent; color:inherit; padding:6px; min-width:40px; }
        header h1 { font-size:20px; font-weight:500; margin:0; }
        header #refresh { margin-inline-start:auto; }
        .routing-page { display:grid; gap:18px; grid-template-columns:minmax(0,1fr); padding-bottom:30px; }
        ha-card { display:block; background:var(--card-background-color); border-radius:var(--ha-card-border-radius,12px); }
        .settings, .active { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(230px,100%),1fr)); gap:18px; }
        .active { margin:20px 0; }
        .active strong { display:block; font-size:18px; margin:5px 0; }
        .active .help { margin:0; }
        #issues { white-space:pre-line; color:var(--error-color); }
        #last { margin-bottom:12px; }
        details { padding:14px 0 0; border-top:1px solid var(--divider-color); }
        summary { cursor:pointer; font-weight:500; }
        details .settings { margin-top:14px; }
        select { text-overflow:ellipsis; }
        .tools { display:flex; gap:10px; align-items:end; flex-wrap:wrap; margin-top:16px; }
        .tools label { min-width:0; flex:auto; }
        .rule-body, .rule, .rule-identity, .conditions, .voice-section, .field { min-width:0; }
        .rule-body { grid-template-columns: minmax(210px, 30%) minmax(0,1fr); }
        .condition-host { overflow:auto; }
        .save-bar { position:sticky; bottom:0; z-index:2; background:var(--card-background-color); padding-bottom:12px; }
        #editor { overflow:visible; }
        .always-on { margin:12px 18px; color:var(--warning-color, #b56200); }
        .warn { color:var(--warning-color, #b56200); font-size:13px; }
        @container (max-width: 930px) {
          .rule-body, .rule-head { grid-template-columns: minmax(0,1fr); }
          .rule-head-actions { justify-content:flex-start; }
          .routing-shell { padding:16px; }
          .tools label { flex-basis:100%; }
          .save-bar { gap:8px; }
        }
      </style>
      <header>
        <button id="menu" aria-label="Menu" title="Menu">☰</button>
        <button id="back" aria-label="Back" title="Back to integrations">←</button>
        <h1>Adaptive TTS</h1>
        <button id="refresh" title="Reload settings" aria-label="Reload settings">↻</button>
      </header>
      <main class="routing-page">
        <ha-card class="routing-shell">
          <label class="field"><span class="field-label">Adaptive TTS entity</span>
            <select id="routing-engine" disabled></select>
          </label>
          <div id="selection" hidden>
            <div class="active">
              <div><span class="help">Active voice · default request</span><strong id="active-voice"></strong><span id="reason"></span></div>
              <div><span class="help">Next request</span><strong id="pending"></strong></div>
              <div><span class="help">Persistent override</span><strong id="persistent"></strong><span id="expiry"></span></div>
            </div>
            <div id="last" class="help"></div>
            <p class="help" id="last-error"></p>
            <p class="help" id="failover"></p>
            <button type="button" class="secondary" id="retry-primary" hidden>Retry now</button>
            <p id="issues" role="status"></p>
            ${simulatorFields}
            <details id="providers">
              <summary>Speech providers</summary>
              <div class="settings">
                <label class="field">Primary provider<select id="primary"></select></label>
                <label class="field">Backup provider<select id="backup"></select></label>
              </div>
              <p class="help">The backup receives the reply only if the primary fails before audio starts. Changing the primary clears its overrides and keeps the rules. Changing the backup resets its voices. Use Save changes below to apply changes.</p>
              <div id="speech-settings">${settingsFields}</div>
            </details>
          </div>
        </ha-card>
        <ha-card class="routing-shell" id="editor">
          <h2>Conditional voice routing</h2>
          <p class="intro">The first matching enabled rule wins. Manual overrides take priority over rules.</p>
          <div id="actions" class="tools" hidden>
            <label class="field" id="copy-label">Copy rules from<select id="copy-source"></select></label>
            <button id="copy" class="secondary">Append rules</button>
            <button id="add-rule">+ Add rule</button>
          </div>
          <div id="rules" class="rules"></div>
          <div class="save-bar">
            <button id="save-rules" disabled>Save changes</button>
            <span id="routing-status" class="status" role="status"></span>
          </div>
        </ha-card>
        <div id="tools"></div>
      </main>`;
    const catalog = (engine, language) => this._catalog(engine, language);
    this._settings = new SpeechSettings(
      this.shadowRoot,
      () => this._hass?.language,
      () => this._changed(),
      catalog,
    );
    this._simulator = new VoiceSimulator(
      this.shadowRoot,
      () => this._hass?.language,
      catalog,
      (msg) => this._hass.callWS(msg),
    );
    this._el("routing-engine").onchange = () => void this._switch(this._el("routing-engine").value);
    this._el("menu").onclick = () =>
      this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true }));
    this._el("back").onclick = () => {
      if (!this._confirmLeave()) return;
      this._dirty = false;
      history.pushState(null, "", "/config/integrations/integration/adaptive_tts");
      window.dispatchEvent(new CustomEvent("location-changed"));
    };
    this._el("refresh").onclick = () => {
      if (!this._saving && !this._loading && this._confirmLeave()) void this._load();
    };
    this._el("retry-primary").onclick = async () => {
      const entity_id = this._entityId;
      try {
        await this._hass.callWS({ type: "adaptive_tts/retry_primary", entity_id });
        if (entity_id === this._entityId) this._setStatus("Retry delays cleared. The next synthesis will use normal routing.");
      } catch {
        if (entity_id === this._entityId) this._setStatus("Could not reset retries.", true);
      }
    };
    this._el("add-rule").onclick = () => this._addRule();
    this._el("save-rules").onclick = () => void this._save();
    this._el("copy").onclick = () => void this._copy();
    this._el("primary").onchange = () => {
      this._settings.renderLanguages(this._provider());
      this._changed("Save to change the primary provider. Check the rules for compatible voices.");
      this._renderRules();
    };
    this._el("backup").onchange = () => {
      this._settings.renderBackup(this._backup());
      this._changed();
    };
  }
  async _load() {
    this._loading = true;
    const id = ++this._loadId;
    this._el("routing-engine").disabled = true;
    this._reset();
    this._setStatus("Loading…");
    try {
      try {
        await loadConditionEditor(this._hass);
      } catch {
        // Keep provider settings and the rest of each rule editable.
      }
      const data = await this._hass.callWS({ type: "adaptive_tts/info" });
      if (id !== this._loadId) return;
      this._info = data;
      this._loaded = true;
      const engines = data.engines.filter((item) => item.is_adaptive);
      const select = this._el("routing-engine");
      select.replaceChildren();
      for (const item of engines) {
        select.append(
          new Option(item.name + (item.available === false ? " — unavailable" : ""), item.engine_id),
        );
      }
      if (!engines.length) {
        this._setStatus("Create an Adaptive TTS entity before adding routing rules.");
        return;
      }
      select.disabled = false;
      const requested = new URLSearchParams(location.search).get("config_entry");
      const selected = requested
        ? engines.find((item) => item.config_entry_id === requested)
        : engines.find((item) => item.available !== false) || engines[0];
      if (!selected) {
        select.prepend(new Option("Choose an entity", ""));
        select.value = "";
        this._setStatus("This configuration entry is unavailable. Choose another entity.", true);
        return;
      }
      select.value = selected.engine_id;
      await this._switch(selected.engine_id);
    } catch (error) {
      if (id !== this._loadId) return;
      this._loaded = true;
      this._setStatus(this._errorText(error) + " Use Reload settings to retry.", true);
    } finally {
      this._loading = false;
    }
  }

  _reset() {
    this._stopWatching();
    this._simulator.clear();
    this._entityId = null;
    this._engineMetadata = null;
    this._sensorState = null;
    this._rules = [];
    this._dirty = false;
    this._collapsed.clear();
    this._voices = new Map();
    this._el("selection").hidden = true;
    this._el("actions").hidden = true;
    this._el("save-rules").disabled = true;
    this._el("rules").replaceChildren();
    this._el("tools").replaceChildren();
  }

  async _switch(entityId) {
    const select = this._el("routing-engine");
    if (
      this._saving ||
      (this._dirty && !globalThis.confirm("Discard unsaved routing changes and switch Adaptive TTS entity?"))
    ) {
      select.value = this._entityId;
      return;
    }
    const id = ++this._loadId;
    this._reset();
    if (!entityId) return;
    this._setStatus("Loading rules…");
    try {
      const known = this._info.engines.find((item) => item.engine_id === entityId);
      const [result, metadata] = await Promise.all([
        this._hass.callWS({ type: "adaptive_tts/routing_get", entity_id: entityId }),
        this._hass.callWS({ type: "adaptive_tts/engine", engine_id: entityId }).catch(() => known),
      ]);
      if (this._loadId !== id) return;
      if (!Array.isArray(result.rules)) throw new Error("Cannot read the stored rules.");
      this._base = structuredClone(result.rules);
      this._rules = structuredClone(result.rules);
      this._engineMetadata = { ...known, ...metadata };
      this._entityId = entityId;
      this._available = this._availability();
      const entry = this._engineMetadata.config_entry_id;
      if (entry) {
        const url = new URL(location.href);
        url.searchParams.set("config_entry", entry);
        history.replaceState(history.state, "", url);
      }
      this._renderStatus(this._engineMetadata.status);
      void this._watchStatus();
      this._renderProviders();
      this._simulator.load(entityId, this._engineMetadata);
      this._el("selection").hidden = false;
      this._el("actions").hidden = false;
      this._el("save-rules").disabled = false;
      this._renderRules();
      this._mountTools();
      this._setStatus("Rules loaded.");
    } catch (err) {
      if (id !== this._loadId) return;
      this._reset();
      this._setStatus(this._errorText(err) + " Use Reload settings to retry.", true);
    }
  }

  _mountTools() {
    const tools = document.createElement("adaptive-tts-panel");
    const { underlying_entity_id, backup_entity_id } = this._engineMetadata;
    const ids = [this._entityId, underlying_entity_id, backup_entity_id].filter(Boolean);
    tools.context = {
      backup: backup_entity_id,
      engines: ids
        .map((id) =>
          id === this._entityId
            ? this._engineMetadata
            : this._info.engines.find((item) => item.engine_id === id),
        )
        .filter(Boolean),
      pipelines: (this._info.pipelines || []).filter((item) => ids.includes(item.tts_engine)),
    };
    this._el("tools").replaceChildren(tools);
    tools.hass = this._hass;
    tools.addEventListener("override-changed", () => void this._refreshMetadata());
  }

  async _refreshMetadata(availabilityChanged = false) {
    const id = this._loadId;
    const ticket = (this._metadataTicket = Symbol());
    try {
      // The initial provider list may predate the backup's first connection.
      const backupId = availabilityChanged && this._el("backup").value;
      const [info, backup] = await Promise.all([
        this._hass.callWS({ type: "adaptive_tts/engine", engine_id: this._entityId }),
        backupId
          ? this._hass.callWS({ type: "adaptive_tts/engine", engine_id: backupId }).catch(() => null)
          : null,
      ]);
      if (id !== this._loadId || ticket !== this._metadataTicket) return;
      if (this._draftProviderConflict(info)) {
        this._setStatus("Providers changed elsewhere. Review your edits before reloading.", true);
        return;
      }
      if (backupId && backup?.engine_id === backupId) {
        const engines = this._info.engines;
        const index = engines.findIndex((item) => item.engine_id === backupId);
        if (index < 0) engines.push(backup);
        else engines[index] = backup;
      }
      this._engineMetadata = info;
      this._available = this._availability();
      this._renderStatus(info.status);
      if (availabilityChanged) this._el("tools").firstElementChild?.refreshProvider?.();
      this._voices.clear();
      if (availabilityChanged) this._simulator.refreshLanguages(info);
      if (!this._dirty && !this._saving) {
        this._renderProviders();
        this._renderRules();
      } else if (availabilityChanged) {
        // Keep the live condition editor, the draft and the current order intact.
        const cards = this._el("rules").children;
        this._rules.forEach((rule, index) => {
          if (!cards[index]?.querySelector(".voice-host")) return;
          this._refreshRuleOptions(cards[index], rule, index);
          void this._populateVoices(cards[index], rule);
        });
        this._settings.renderLanguages(this._provider());
        this._settings.renderBackup(this._backup());
      }
      return true;
    } catch {
      /* An entry may still be reloading. Preserve the draft. */
    }
  }

  _stopWatching() {
    this._watching = null;
    this._unsubStatus?.();
    this._unsubStatus = null;
  }

  async _watchStatus() {
    const connection = this._hass.connection;
    if (!this.isConnected || !connection?.subscribeMessage) return;
    this._stopWatching();
    const ticket = (this._watching = Symbol());
    try {
      const unsubscribe = await connection.subscribeMessage(
        (status) => {
          if (this._watching === ticket) this._renderStatus(status);
        },
        { type: "adaptive_tts/subscribe_status", entity_id: this._entityId },
      );
      if (this._watching === ticket) this._unsubStatus = unsubscribe;
      else unsubscribe();
    } catch {
      // The sensor remains a fallback on an older server or during reload.
      if (this._watching === ticket) this._watching = null;
    }
  }

  _renderStatus(status = {}) {
    const ruleLabel = (item) => (item.rule_position ? item.rule_position + ". " + item.rule : item.rule);
    const voice = (item) =>
      item?.voice
        ? [item.voice_name || item.voice, item.language && languageName(item.language, this._hass.language)]
            .filter(Boolean)
            .join(" · ")
        : "None";
    this._el("active-voice").textContent = status.voice
      ? voice(status)
      : status.reason === "Unavailable"
        ? "Unavailable"
        : "Provider default";
    this._el("reason").textContent = [status.reason, ruleLabel(status), status.provider]
      .filter(Boolean)
      .join(" · ");
    this._el("pending").textContent =
      voice(status.next_request) +
      (status.next_request?.until ? " · Until " + new Date(status.next_request.until).toLocaleString() : "");
    this._el("persistent").textContent = voice(status.persistent);
    this._el("expiry").textContent = status.persistent?.until
      ? "Until " + new Date(status.persistent.until).toLocaleString()
      : "";
    this._el("last").textContent = status.last
      ? "Last synthesis · " +
        [
          status.last.voice_name || status.last.voice || "Provider default",
          status.last.provider,
          status.last.reason,
          ruleLabel(status.last),
        ]
          .filter(Boolean)
          .join(" · ")
      : "";
    const retries = Object.entries(status.retry_at || {});
    this._el("failover").textContent = [
      status.backup_since && "Using backup since " + new Date(status.backup_since).toLocaleString(),
      !status.backup_since && status.last_backup_at &&
        "Last used backup " + new Date(status.last_backup_at).toLocaleString(),
      status.recovery_pending && "Primary recovery unconfirmed",
      status.primary_error,
      ...retries.map(
        ([key, time]) =>
          (status.retry_labels?.[key] || (key === "primary" ? "Primary" : "Rule voice")) +
          " will retry on demand after " +
          new Date(time).toLocaleTimeString(),
      ),
    ]
      .filter(Boolean)
      .join(" · ");
    this._el("retry-primary").hidden = !retries.length;
    const error = status.last_error;
    this._el("last-error").textContent = error
      ? [
          "Last error",
          new Date(error.time).toLocaleString(),
          error.provider,
          error.attempt,
          error.reason,
          error.recovered_by && "Recovered with " + error.recovered_by,
          error.recovery,
        ]
          .filter(Boolean)
          .join(" · ")
      : "";
    this._el("issues").textContent = [
      this._engineMetadata.primary_available === false
        ? "Primary provider unavailable. Saved voice IDs are preserved."
        : "",
      status.suspended
        ? (status.blocked ? "Speech blocked. Change or clear the required voice. " : "Override suspended. ") +
          status.suspended
        : "",
      ...Object.entries(status.rule_errors || {}).map(([name, error]) => name + " — " + error),
    ]
      .filter(Boolean)
      .join("\n");
  }

  _renderProviders() {
    const providers = this._info.engines.filter((item) => !item.is_adaptive);
    const meta = this._engineMetadata;
    for (const [id, value] of [
      ["primary", meta.underlying_entity_id],
      ["backup", meta.backup_entity_id],
    ]) {
      const select = this._el(id);
      select.replaceChildren();
      if (id === "backup") select.append(new Option("None", ""));
      for (const provider of providers)
        select.append(new Option(provider.name + " · " + provider.engine_id, provider.engine_id));
      if (value && !providers.some((item) => item.engine_id === value))
        select.append(new Option(value + " — unavailable", value));
      select.value = value || "";
    }
    const copy = this._el("copy-source");
    copy.replaceChildren();
    for (const item of this._info.engines) {
      if (item.is_adaptive && item.engine_id !== this._entityId)
        copy.append(new Option(item.name, item.engine_id));
    }
    this._el("copy-label").hidden = this._el("copy").hidden = !copy.options.length;
    this._el("copy").disabled = false;
    this._settings.load(meta.settings, this._provider(), this._backup());
  }

  _backup() {
    const id = this._el("backup").value;
    if (!id) return null;
    return this._info.engines.find((item) => item.engine_id === id) || { engine_id: id };
  }

  _changed(message = "Unsaved changes.") {
    this._dirty = true;
    this._revision++;
    this._setStatus(message);
    for (const result of this.shadowRoot.querySelectorAll(".test-condition-result")) result.textContent = "";
  }

  async _copy() {
    const id = this._loadId;
    const button = this._el("copy");
    button.disabled = true;
    try {
      const source = this._el("copy-source").value;
      const { rules } = await this._hass.callWS({ type: "adaptive_tts/routing_get", entity_id: source });
      if (id !== this._loadId) return;
      if (!rules.length) return this._setStatus("The selected entity has no rules.");
      if (rules.length + this._rules.length > 50) throw new Error("Copying would exceed 50 rules.");
      for (const rule of structuredClone(rules))
        this._rules.push({ ...rule, id: newId(), name: this._uniqueName(rule.name) });
      this._changed("Rules copied. Review voices and save to apply.");
      this._renderRules();
    } catch (err) {
      if (id === this._loadId) this._setStatus(this._errorText(err), true);
    } finally {
      if (id === this._loadId) button.disabled = false;
    }
  }

  _uniqueName(source) {
    const names = new Set(this._rules.map((rule) => rule?.name?.trim()));
    if (source && !names.has(source)) return source;
    for (let i = source ? 1 : this._rules.length + 1; ; i++) {
      const suffix = i === 1 ? " (copy)" : " (copy " + i + ")";
      const name = source ? source.slice(0, 100 - suffix.length) + suffix : "Routing rule " + i;
      if (!names.has(name)) return name;
    }
  }

  _duplicate(index) {
    if (this._rules.length >= 50) return;
    const copy = structuredClone(this._rules[index]);
    copy.id = newId();
    copy.name = this._uniqueName(copy.name);
    this._rules.splice(index + 1, 0, copy);
    this._changed("Rule duplicated. Review the copy and save.");
    this._renderRules();
  }

  _addRule() {
    if (!this._entityId || this._rules.length >= 50) return;
    const info = this._provider();
    const language = info.default_language || info.supported_languages?.[0] || "";
    this._rules.push({
      id: newId(),
      name: this._uniqueName(),
      enabled: true,
      conditions: [],
      language: language || null,
      voice: "",
      ...(language ? { match_language: language.replaceAll("_", "-").split("-")[0] } : {}),
    });
    this._newVoices.add(this._rules.at(-1));
    this._suggestedLanguages.add(this._rules.at(-1));
    this._changed("New rule added. Set its conditions and save.");
    this._renderRules();
  }

  _provider() {
    const id = this._el("primary").value;
    if (!id || id === this._engineMetadata.underlying_entity_id) return this._engineMetadata;
    return this._info.engines.find((item) => item.engine_id === id) || {};
  }
  _renderRules() {
    const container = this._el("rules");
    container.replaceChildren();
    const add = this._el("add-rule");
    add.textContent = this._rules.length ? "+ Add rule" : "+ Add first rule";
    add.disabled = this._rules.length >= 50;
    if (!this._rules.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = "No routing rules yet. Add one to choose a voice using Home Assistant conditions.";
      container.append(empty);
      return;
    }
    // Append synchronously. A late catalogue can only update its own attached card.
    this._rules.forEach((rule, index) => this._renderCard(container, rule, index));
  }

  _renderCard(container, rule, index) {
    const card = document.createElement("section");
    card.className = "rule";
    container.append(card);
    if (!rule || typeof rule !== "object" || Array.isArray(rule)) {
      card.textContent = "Unreadable rule " + (index + 1) + " ";
      const remove = document.createElement("button");
      remove.textContent = "Remove invalid rule";
      remove.onclick = () => this._delete(index);
      card.append(remove);
      return;
    }
    card.innerHTML = `
      <div class="rule-head">
        <div class="rule-identity">
          <span class="priority">Priority ${index + 1}</span>
          <label class="field"><span class="field-label">Rule name</span><input class="rule-name" type="text" maxlength="100"></label>
        </div>
        <div class="rule-head-actions">
          <label class="enabled"><input class="rule-enabled" type="checkbox"> Enabled</label>
          <div class="rule-actions">
            <button class="secondary icon move-up" aria-label="Move rule up" title="Move rule up">↑</button>
            <button class="secondary icon move-down" aria-label="Move rule down" title="Move rule down">↓</button>
            <button class="secondary collapse"></button>
            <button class="secondary duplicate-rule">Duplicate</button>
            <button class="secondary danger delete-rule">Delete</button>
          </div>
        </div>
      </div>
      <p class="always-on" role="status" hidden>All conditions are disabled. This rule always matches eligible requests.</p>
      <div class="rule-body">
        <div class="voice-section">
          <label class="field">When the incoming language is
            <input type="text" class="match-language" placeholder="Any language" maxlength="64">
            <datalist></datalist>
            <span class="help">Use en for all English varieties or en-GB for British English. Leave blank for any language.</span>
          </label>
          <label class="field">Speak in<select class="rule-language"></select></label>
          <label class="field">Voice<span class="voice-host"></span><span class="warn"></span></label>
          <label><input type="checkbox" class="respect-voice"> Skip when a voice was requested</label>
          <label class="field">Speed<input class="speed" type="text" maxlength="64" placeholder="Provider default"></label>
          <label class="field">Style<input class="style" type="text" maxlength="100" placeholder="Provider default"></label>
        </div>
        <div class="conditions">
          <div class="section-heading"><h3>Conditions</h3></div>
          <p class="help">All enabled conditions must match. Combine conditions with AND, OR or NOT.</p>
          <div class="condition-host"></div>
          <div class="routing-test-actions">
            <button class="secondary test-conditions" type="button">Test conditions</button>
            <span class="status test-condition-result" role="status"></span>
          </div>
        </div>
      </div>`;
    const q = (key) => card.querySelector("." + key);
    const enabled = q("rule-enabled");
    enabled.checked = rule.enabled !== false;
    card.classList.toggle("disabled", !enabled.checked);
    const warnAlways = () => {
      q("always-on").hidden =
        !enabled.checked ||
        !Array.isArray(rule.conditions) ||
        !rule.conditions.length ||
        !rule.conditions.every((condition) => condition?.enabled === false);
    };
    warnAlways();
    enabled.onchange = () => {
      rule.enabled = enabled.checked;
      warnAlways();
      card.classList.toggle("disabled", !enabled.checked);
      this._changed();
    };
    q("rule-name").value = rule.name || "";
    q("rule-name").oninput = (event) => {
      rule.name = event.target.value;
      this._changed();
    };
    q("move-up").disabled = index === 0;
    q("move-down").disabled = index === this._rules.length - 1;
    q("move-up").onclick = () => this._move(index, -1);
    q("move-down").onclick = () => this._move(index, 1);
    q("duplicate-rule").disabled = this._rules.length >= 50;
    q("duplicate-rule").onclick = () => this._duplicate(index);
    q("delete-rule").onclick = () => this._delete(index);
    q("test-conditions").onclick = () => void this._testRoutingConditions(index, card);

    const collapse = () => {
      const hidden = this._collapsed.has(rule.id);
      q("rule-body").hidden = hidden;
      q("collapse").textContent = hidden ? "Expand" : "Collapse";
      q("collapse").setAttribute("aria-expanded", String(!hidden));
    };
    q("collapse").onclick = () => {
      if (!this._collapsed.delete(rule.id)) this._collapsed.add(rule.id);
      collapse();
    };
    collapse();

    this._refreshRuleOptions(card, rule, index);
    const language = q("rule-language");
    language.onchange = () => {
      if (language.value && this._suggestedLanguages.has(rule)) {
        rule.match_language = language.value.replaceAll("_", "-").split("-")[0];
        q("match-language").value = rule.match_language;
      }
      rule.language = language.value || null;
      rule.voice = "";
      this._newVoices.add(rule);
      this._changed();
      void this._populateVoices(card, rule);
    };
    void this._populateVoices(card, rule);
    for (const key of ["match_language", "speed", "style"]) {
      const field = q(key.replace("_", "-"));
      field.value = rule[key] ?? "";
      if (key === "match_language") {
        field.onchange = () => {
          if (!rule.language) void this._populateVoices(card, rule);
        };
      }
      field.oninput = () => {
        if (key === "match_language") this._suggestedLanguages.delete(rule);
        const value = field.value.trim();
        if (!value) delete rule[key];
        else rule[key] = key === "speed" && Number.isFinite(Number(value)) ? Number(value) : value;
        this._changed();
      };
    }
    q("respect-voice").checked = Boolean(rule.respect_voice);
    q("respect-voice").onchange = (event) => {
      rule.respect_voice = event.target.checked;
      this._changed();
    };
    if (!customElements.get("ha-selector")) {
      q("condition-host").textContent =
        "The Home Assistant condition editor could not load. Reload settings to try again.";
      return;
    }
    const selector = document.createElement("ha-selector");
    selector.hass = this._hass;
    selector.selector = { condition: {} };
    selector.value = structuredClone(rule.conditions || []);
    selector.addEventListener("value-changed", (event) => {
      if (!card.isConnected) return;
      rule.conditions = structuredClone(event.detail.value || []);
      warnAlways();
      this._changed();
    });
    q("condition-host").append(selector);
  }

  _refreshRuleOptions(card, rule, index) {
    const q = (key) => card.querySelector("." + key);
    const info = this._provider();
    const language = q("rule-language");
    for (const key of ["speed", "style"]) {
      q(key).parentElement.hidden = Boolean(
        info.supported_options && !info.supported_options.includes(key) && !rule[key],
      );
    }
    const languages = info.supported_languages || [];
    const suggestions = card.querySelector("datalist");
    suggestions.replaceChildren();
    language.replaceChildren();
    suggestions.id = "locales-" + index;
    q("match-language").setAttribute("list", suggestions.id);
    for (const code of new Set(
      languages.flatMap((item) => [item.replaceAll("_", "-").split("-")[0], item]),
    )) {
      suggestions.append(new Option(languageName(code, this._hass.language), code));
    }
    language.append(new Option("Incoming language", ""));
    for (const code of languages) language.append(new Option(languageName(code, this._hass.language), code));
    if (rule.language && !languages.includes(rule.language))
      language.append(new Option(rule.language + " — unavailable", rule.language));
    language.value = rule.language || "";
  }

  _catalog(engine, language) {
    const key = JSON.stringify([engine, language]);
    const cache = this._voices;
    if (!cache.has(key)) {
      cache.set(
        key,
        this._hass.callWS({ type: "adaptive_tts/engine", engine_id: engine, language }).catch(() => {
          cache.delete(key);
          return null;
        }),
      );
    }
    return cache.get(key);
  }

  async _populateVoices(card, rule) {
    const provider = this._provider();
    const engine = provider.engine_id || this._entityId;
    const match = rule.match_language?.replaceAll("_", "-").toLowerCase();
    const language =
      rule.language ||
      (match &&
        provider.supported_languages?.find((item) => {
          const code = item.replaceAll("_", "-").toLowerCase();
          return code === match || code.split("-")[0] === match;
        })) ||
      provider.default_language;
    const host = card.querySelector(".voice-host");
    const warning = card.querySelector(".voice-host + .warn");
    const token = (host.ticket = Symbol());
    if (!host.firstElementChild || this._newVoices.has(rule)) host.textContent = "Loading voices…";
    warning.textContent = "";
    let info;
    if (language && provider.primary_available !== false && provider.available !== false) {
      info = await this._catalog(engine, language);
    }
    if (!card.isConnected || host.ticket !== token) return;
    const voices = info?.voices || [];
    const enumerated = info?.voices_enumerated ?? Boolean(voices.length);
    const control = document.createElement(enumerated ? "select" : "input");
    control.className = "rule-voice";
    if (enumerated) {
      for (const item of voices) control.append(new Option(item.name || item.voice_id, item.voice_id));
      if (rule.voice && !voices.some((item) => item.voice_id === rule.voice)) {
        control.append(new Option(rule.voice + " — unavailable", rule.voice));
        warning.textContent = "Saved voice unavailable. Choose a replacement or keep this ID.";
      }
      if (!voices.length && !rule.voice) control.append(new Option("No voices available", ""));
      if (!rule.voice && this._newVoices.has(rule) && voices.length) rule.voice = voices[0].voice_id;
      if (!rule.voice && voices.length && !this._newVoices.has(rule))
        control.prepend(new Option("Choose a voice", ""));
    } else {
      control.type = "text";
      control.placeholder = "Provider voice ID";
      if (!info || info.metadata_errors?.voices)
        warning.textContent = "Cannot check voices. You can keep or enter a voice ID.";
    }
    control.value = rule.voice || "";
    this._newVoices.delete(rule);
    control.oninput = () => {
      rule.voice = control.value;
      if (voices.some((item) => item.voice_id === rule.voice)) warning.textContent = "";
      this._changed();
    };
    control.onchange = control.oninput;
    host.replaceChildren(control);
  }

  _move(index, delta) {
    const target = index + delta;
    if (target < 0 || target >= this._rules.length) return;
    [this._rules[index], this._rules[target]] = [this._rules[target], this._rules[index]];
    this._changed("Priority changed. Save to apply the new order.");
    this._renderRules();
  }

  _delete(index) {
    this._rules.splice(index, 1);
    this._changed("Rule removed. Save to apply this change.");
    this._renderRules();
  }
  async _save() {
    const entityId = this._entityId;
    if (this._saving || !entityId || this._el("routing-engine").value !== entityId) return;
    const revision = this._revision;
    const meta = this._engineMetadata;
    const primary = this._el("primary").value;
    const backup = this._el("backup").value || null;
    const changing =
      primary !== (meta.underlying_entity_id || "") || backup !== (meta.backup_entity_id || null);
    try {
      const settings = this._settings.payload();
      const rules = structuredClone(this._rules);
      for (const [index, rule] of rules.entries()) {
        if (!rule?.name?.trim()) throw new Error("Rule " + (index + 1) + " needs a name.");
        rule.name = rule.name.trim();
        if (!rule.conditions?.length) throw new Error(rule.name + " needs at least one condition.");
        if (!rule.voice?.trim()) throw new Error("Select or enter a voice for " + rule.name + ".");
      }
      if (changing && (!primary || primary === backup))
        throw new Error("Select distinct primary and backup providers.");
      if (
        changing &&
        primary !== meta.underlying_entity_id &&
        !confirm(
          "Change the primary provider and clear its voice overrides? Your routing rules will be kept.",
        )
      )
        return;
      this._saving = true;
      for (const id of ["save-rules", "routing-engine", "primary", "backup", "refresh"])
        this._el(id).disabled = true;
      this._setStatus("Validating and saving…");
      const result = await this._hass.callWS({
        type: "adaptive_tts/routing_save",
        entity_id: entityId,
        rules,
        base_rules: this._base,
        ...settings,
        ...(meta.config_entry_id ? { config_entry_id: meta.config_entry_id } : {}),
        ...(meta.underlying_entity_id
          ? {
              providers: {
                primary,
                backup,
                previous_primary: meta.underlying_entity_id,
                previous_backup: meta.backup_entity_id || null,
              },
            }
          : {}),
      });
      if (this._entityId !== entityId) return;
      this._metadataTicket = Symbol();
      this._base = structuredClone(result.rules);
      if (result.settings) {
        this._settings.base = structuredClone(result.settings);
        this._engineMetadata.settings = meta.settings = result.settings;
      }
      this._simulator.clear();
      if (changing) {
        this._engineMetadata = meta;
        meta.underlying_entity_id = primary;
        meta.backup_entity_id = backup;
        this._voices.clear();
      }
      if (revision !== this._revision) {
        this._setStatus("Saved. Newer edits are still unsaved.");
      } else {
        this._dirty = false;
        this._rules = structuredClone(this._base);
        this._renderRules();
        this._setStatus("Changes saved.", false, true);
      }
      if (changing) void this._providerReloaded(entityId);
    } catch (err) {
      this._setStatus(this._errorText(err), true);
    } finally {
      this._saving = false;
      for (const id of ["save-rules", "routing-engine", "primary", "backup", "refresh"])
        this._el(id).disabled = false;
    }
  }

  async _providerReloaded(entityId) {
    const id = this._loadId;
    this._el("tools").replaceChildren();
    for (const delay of [200, 500, 1000, 2000, 4000]) {
      await new Promise((resolve) => setTimeout(resolve, delay));
      if (id !== this._loadId || !this.isConnected || this._entityId !== entityId) return;
      if (await this._refreshMetadata()) {
        this._mountTools();
        this._simulator.load(entityId, this._engineMetadata);
        return;
      }
    }
    this._setStatus("Settings saved. Reload settings when the provider is available.", true);
  }
  async _testRoutingConditions(index, row) {
    const button = row.querySelector(".test-conditions");
    const status = row.querySelector(".test-condition-result");
    const rule = this._rules?.[index];
    const revision = this._revision;
    if (!rule) return;

    button.disabled = true;
    status.className = "status test-condition-result";
    status.textContent = "Testing against current Home Assistant state…";
    try {
      const result = await this._hass.callWS({
        type: "adaptive_tts/routing_test",
        target_index: index,
        language: rule.match_language || this._provider().default_language,
        rules: this._rules.map((item) => ({
          name: item.name,
          match_language: item.match_language,
          respect_voice: item.respect_voice,
          enabled: item.enabled !== false,
          conditions: item.conditions || [],
        })),
      });

      if (revision !== this._revision || !row.isConnected) return;
      if (!result.matches) {
        status.textContent = "Does not match now.";
      } else if (!result.enabled) {
        status.textContent = "Matches now, but this rule is disabled.";
      } else if (result.would_win) {
        status.textContent = "Matches now — this rule would be selected.";
        status.classList.add("success");
      } else if (result.winner_name) {
        status.textContent = `Matches now, but higher-priority rule “${result.winner_name}” would be selected first.`;
      } else {
        status.textContent = "Matches now.";
      }
    } catch (err) {
      if (revision !== this._revision || !row.isConnected) return;
      status.textContent = `Cannot test: ${this._errorText(err)}`;
      status.classList.add("error");
    } finally {
      button.disabled = false;
    }
  }

  _setStatus(text, error = false, success = false) {
    const status = this.shadowRoot?.getElementById("routing-status");
    if (!status) return;
    status.textContent = text || "";
    status.className = `status${error ? " error" : success ? " success" : ""}`;
  }

  _errorText(err) {
    return err?.message || err?.body?.message || String(err || "Unknown error");
  }
}

if (!customElements.get("adaptive-tts-root-panel")) {
  customElements.define("adaptive-tts-root-panel", AdaptiveTtsRootPanel);
}
