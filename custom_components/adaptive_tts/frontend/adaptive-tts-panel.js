class AdaptiveTtsPanel extends HTMLElement {
  _languageName(code) {
    try {
      const language = new Intl.DisplayNames([this._hass.language || "en"], { type: "language" }).of(
        code.replaceAll("_", "-"),
      );
      return language && language !== code ? language + " (" + code + ")" : code;
    } catch {
      return code;
    }
  }

  set hass(value) {
    const previousAvailability = this._selectedAvailability;
    this._hass = value;
    if (this.isConnected && !this._loaded && !this._loading && !this._loadFailed) {
      this._load();
      return;
    }
    if (this.isConnected && this._loaded && !this._loading) {
      const currentAvailability = this._selectedAvailabilitySnapshot(value);
      this._selectedAvailability = currentAvailability;
      if (previousAvailability) {
        void this._handleAvailabilityTransitions(previousAvailability, currentAvailability);
      }
    }
  }

  connectedCallback() {
    if (!this.shadowRoot) this._render();
    if (this._hass && !this._loaded && !this._loading) this._load();
  }

  _render() {
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; color: var(--primary-text-color); }
        .page { max-width: 1040px; margin: 0 auto; display: grid; gap: 20px; }
        ha-card { display:block; min-width:0; padding: 24px; }
        h2 { margin: 0 0 8px; font-size: 20px; font-weight: 500; }
        .intro { color: var(--secondary-text-color); margin: 0 0 24px; }
        .grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
        label { min-width: 0; display: flex; flex-direction: column; gap: 6px; font-size: 13px; color: var(--secondary-text-color); }
        select, input, textarea {
          box-sizing: border-box; width: 100%; padding: 10px 12px;
          color: var(--primary-text-color); background: var(--card-background-color);
          border: 1px solid var(--divider-color); border-radius: 4px; font: inherit;
        }
        textarea { min-height: 120px; resize: vertical; }
        .option-json { min-height: 72px; }
        [hidden] { display:none !important; }
        .full { grid-column: 1 / -1; }
        .actions { margin-top: 18px; display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
        button {
          border: 0; border-radius: 4px; padding: 10px 18px; cursor: pointer;
          color: var(--text-primary-color); background: var(--primary-color); font: inherit;
        }
        button.secondary {
          color: var(--primary-text-color); background: transparent;
          border: 1px solid var(--divider-color);
        }
        button[disabled] { opacity: .55; cursor: default; }
        .error { color: var(--error-color); margin-top: 16px; white-space: pre-wrap; }
        .success { color: var(--success-color, var(--primary-color)); margin-top: 16px; white-space: pre-wrap; }
        #result { display: none; margin-top: 24px; padding-top: 20px; border-top: 1px solid var(--divider-color); }
        audio { width: 100%; margin: 12px 0 16px; }
        dl { display: grid; grid-template-columns: max-content 1fr; gap: 8px 16px; margin: 0; }
        dt { color: var(--secondary-text-color); }
        dd { margin: 0; overflow-wrap: anywhere; }
        code { font-family: var(--code-font-family, monospace); }
        .hint { color: var(--secondary-text-color); font-size: 13px; }
        @media (max-width: 700px) {
          dl { grid-template-columns: minmax(0,1fr); }
          ha-card { padding: 18px; }
          .grid { grid-template-columns: minmax(0, 1fr); }
        }
      </style>
      <div class="page">
        <ha-card>
          <h2>Voice override</h2>
          <p class="intro">Override the saved rules for one announcement, until a specific time or until cleared.</p>
          <div class="grid">
            <label>Duration
              <select id="override-duration">
                <option value="next_request">Next TTS request</option>
                <option value="until_changed">Until changed again</option>
                <option value="until">Until a date and time</option>
              </select>
            </label>
            <label id="deadline" hidden>Until (your local time)<input type="datetime-local" id="override-until"></label>
            <label id="next-expiry">Expire after (seconds)
              <input type="number" min="1" max="86400" step="1" id="expires-in" placeholder="Optional, 1–86400">
            </label>
            <label>Language
              <select id="override-language"></select>
            </label>
            <label>Voice
              <select id="override-voice"></select>
            </label>
          </div>
          <div class="actions">
            <button id="set-override">Set voice override</button>
            <label>Clear
              <select id="override-scope">
                <option value="all">All overrides</option>
                <option value="next_request">Next request only</option>
                <option value="persistent">Persistent or timed only</option>
              </select>
            </label>
            <button id="clear-override" class="secondary">Clear override</button>
            <span class="hint">Persistent overrides survive restarts. A next-request override lasts until the next synthesis, expiry or restart.</span>
          </div>
          <div id="override-error" class="error" role="alert"></div>
          <div id="override-success" class="success" role="status"></div>
        </ha-card>

        <ha-card>
          <h2>Speech preview</h2>
          <p class="intro">Compare saved routing with the provider directly. A preview through Adaptive TTS uses any pending next-request override.</p>
          <div class="grid">
            <label>Assist pipeline
              <select id="pipeline"><option value="">Direct TTS selection</option></select>
            </label>
            <label>Preview through
              <select id="engine"></select>
            </label>
            <label>Language
              <select id="language"></select>
            </label>
            <label id="voice-label">Voice
              <select id="voice"></select>
            </label>
            <div id="options" class="full grid"></div>
            <label class="full">Test text
              <textarea id="message">This is an Adaptive TTS test.</textarea>
            </label>
          </div>
          <div class="actions">
            <button id="generate">Generate</button>
            <span class="hint">Preview audio is temporary and kept in Home Assistant's bounded in-memory TTS cache.</span>
          </div>
          <div id="error" class="error" role="alert"></div>
          <section id="result">
            <strong>Generated preview</strong>
            <audio id="audio" controls></audio>
            <dl>
              <dt>Requested entity</dt><dd><code id="used-engine"></code></dd>
              <dt>Underlying entity</dt><dd><code id="used-underlying"></code></dd>
              <dt>Language</dt><dd><code id="used-language"></code></dd>
              <dt>Options</dt><dd><code id="used-options"></code></dd>
            </dl>
          </section>
        </ha-card>
      </div>`;

    this.shadowRoot.getElementById("override-duration").onchange = (event) => {
      this.shadowRoot.getElementById("deadline").hidden = event.target.value !== "until";
      this.shadowRoot.getElementById("next-expiry").hidden = event.target.value !== "next_request";
    };
    this.shadowRoot
      .getElementById("override-language")
      .addEventListener("change", () => this._overrideLanguageChanged());
    this.shadowRoot.getElementById("set-override").addEventListener("click", () => this._setOverride());
    this.shadowRoot.getElementById("clear-override").addEventListener("click", () => this._clearOverride());
    this.shadowRoot.getElementById("pipeline").addEventListener("change", () => this._pipelineChanged());
    this.shadowRoot.getElementById("engine").addEventListener("change", () => this._engineChanged());
    this.shadowRoot.getElementById("language").addEventListener("change", () => this._languageChanged());
    this.shadowRoot.getElementById("generate").addEventListener("click", () => this._generate());
    this.shadowRoot.getElementById("message").addEventListener("input", () => this._invalidateGeneration());
    this.shadowRoot.getElementById("audio").addEventListener("error", () => this._audioFailed());
  }

  async _load() {
    if (this._loaded || this._loading || !this._hass || !this.shadowRoot) return;
    this._loading = true;
    this._loadFailed = false;
    this._resetLoadControls();
    try {
      const data = this.context || (await this._hass.callWS({ type: "adaptive_tts/info" }));
      this._data = data;
      const pipeline = this.shadowRoot.getElementById("pipeline");
      for (const item of data.pipelines) this._appendOption(pipeline, item.id, item.name);

      const engine = this.shadowRoot.getElementById("engine");
      for (const item of data.engines) {
        const mode = item.is_adaptive
          ? "Adaptive routing"
          : item.engine_id === this.context?.backup
            ? "Backup provider directly"
            : "Primary provider directly";
        const availability = item.available === false ? " — unavailable" : "";
        this._appendOption(engine, item.engine_id, (this.context ? mode : item.name) + availability);
      }
      if (!data.engines.length) throw new Error("No TTS entities are configured.");
      const firstAvailableEngine = data.engines.find((item) => item.available !== false);
      if (firstAvailableEngine) engine.value = firstAvailableEngine.engine_id;

      const wrapper = data.engines.find((item) => item.is_adaptive);
      this._entityId = wrapper?.engine_id;
      this.shadowRoot.getElementById("set-override").disabled = !wrapper;
      this.shadowRoot.getElementById("clear-override").disabled = !wrapper;
      if (wrapper) {
        engine.value = this._entityId;
        await this._overrideEngineChanged();
      } else {
        this._showOverrideError("No Adaptive TTS entities are configured.");
      }

      await this._engineChanged();
      this._loaded = true;
      this._selectedAvailability = this._selectedAvailabilitySnapshot(this._hass);
    } catch (err) {
      this._loaded = false;
      this._loadFailed = true;
      this._showError(err);
      this._showOverrideError(err);
    } finally {
      this._loading = false;
    }
  }

  _resetLoadControls() {
    this._data = null;
    this._engineInfo = null;
    this._engineInfoLanguage = null;
    this._overrideEngineInfo = null;
    this._overrideEngineInfoLanguage = null;
    this._engineRequestId = (this._engineRequestId || 0) + 1;
    this._languageRequestId = (this._languageRequestId || 0) + 1;
    this._overrideEngineRequestId = (this._overrideEngineRequestId || 0) + 1;
    this._overrideLanguageRequestId = (this._overrideLanguageRequestId || 0) + 1;
    this._generationRequestId = (this._generationRequestId || 0) + 1;
    this._invalidateOverrideAction();

    const pipeline = this.shadowRoot.getElementById("pipeline");
    pipeline.replaceChildren();
    this._appendOption(pipeline, "", "Direct TTS selection");
    for (const id of ["engine", "language", "voice", "override-language", "override-voice"]) {
      this.shadowRoot.getElementById(id).replaceChildren();
    }
    this.shadowRoot.getElementById("options").replaceChildren();
    this.shadowRoot.getElementById("set-override").disabled = true;
    this.shadowRoot.getElementById("clear-override").disabled = true;
    this.shadowRoot.getElementById("generate").disabled = true;
    this._clearResult();
    this._clearError();
    this._clearOverrideMessages();
  }

  _appendOption(select, value, label) {
    const option = document.createElement("option");
    option.value = value ?? "";
    option.textContent = label;
    select.append(option);
  }

  _requestIsCurrent(counterName, requestId, selectId, expectedValue) {
    return (
      this[counterName] === requestId &&
      (selectId === "override-engine" ? this._entityId : this.shadowRoot.getElementById(selectId).value) ===
        expectedValue
    );
  }

  _generationFingerprint() {
    const voice = this.shadowRoot.getElementById("voice");
    const message = this.shadowRoot.getElementById("message");
    const options = [...this.shadowRoot.querySelectorAll("[data-option]")].map((input) => [
      input.dataset.option,
      input.dataset.optionType,
      input.value,
    ]);
    return JSON.stringify({
      engine: this.shadowRoot.getElementById("engine").value,
      language: this.shadowRoot.getElementById("language").value,
      voice: voice?.value ?? "",
      message: message?.value ?? "",
      options,
    });
  }

  _generationIsCurrent(requestId, fingerprint) {
    return this._generationRequestId === requestId && this._generationFingerprint() === fingerprint;
  }

  _invalidateGeneration() {
    this._generationRequestId = (this._generationRequestId || 0) + 1;
    this._clearResult();
    this._syncAvailabilityControls();
  }

  _invalidateOverrideAction() {
    this._overrideActionRequestId = (this._overrideActionRequestId || 0) + 1;
  }

  _overrideActionIsCurrent(requestId, context) {
    if (this._overrideActionRequestId !== requestId) return false;
    if (this._entityId !== context.entityId) return false;
    if (
      context.language !== undefined &&
      this.shadowRoot.getElementById("override-language").value !== context.language
    )
      return false;
    if (
      context.voice !== undefined &&
      this.shadowRoot.getElementById("override-voice").value.trim() !== context.voice
    )
      return false;
    if (
      context.until !== undefined &&
      this.shadowRoot.getElementById("override-until").value !== context.until
    )
      return false;
    if (
      context.scope !== undefined &&
      this.shadowRoot.getElementById("override-scope").value !== context.scope
    )
      return false;
    if (
      context.expiry !== undefined &&
      this.shadowRoot.getElementById("expires-in")?.value !== context.expiry
    )
      return false;
    if (
      context.duration !== undefined &&
      this.shadowRoot.getElementById("override-duration").value !== context.duration
    )
      return false;
    return true;
  }

  _entityAvailability(hass, engineId) {
    if (!engineId || !hass?.states) return null;
    const state = hass.states[engineId];
    return Boolean(state && state.state !== "unavailable");
  }

  _selectedAvailabilitySnapshot(hass) {
    const engineId = this.shadowRoot?.getElementById("engine")?.value ?? "";
    const overrideEngineId = this._entityId ?? "";
    return {
      engineId,
      engineAvailable: this._entityAvailability(hass, engineId),
      overrideEngineId,
      overrideEngineAvailable: this._entityAvailability(hass, overrideEngineId),
    };
  }

  async _handleAvailabilityTransitions(previous, current) {
    const previewChanged =
      previous.engineId === current.engineId &&
      current.engineId &&
      previous.engineAvailable !== null &&
      current.engineAvailable !== null &&
      previous.engineAvailable !== current.engineAvailable;
    const overrideChanged =
      previous.overrideEngineId === current.overrideEngineId &&
      current.overrideEngineId &&
      previous.overrideEngineAvailable !== null &&
      current.overrideEngineAvailable !== null &&
      previous.overrideEngineAvailable !== current.overrideEngineAvailable;

    if (previewChanged) await this._engineChanged();
    if (overrideChanged) await this._overrideEngineChanged();
    this._selectedAvailability = this._selectedAvailabilitySnapshot(this._hass);
  }

  _engineAvailable(engineId, info) {
    if (!engineId) return false;
    const live = this._entityAvailability(this._hass, engineId);
    return live === null ? info?.available !== false : live;
  }

  _syncAvailabilityControls() {
    const engineId = this.shadowRoot.getElementById("engine").value;
    const language = this.shadowRoot.getElementById("language").value;
    this.shadowRoot.getElementById("generate").disabled = !(
      (this._generationPendingId == null || this._generationPendingId !== this._generationRequestId) &&
      this._engineInfo &&
      this._engineInfoLanguage === language &&
      this._engineAvailable(engineId, this._engineInfo)
    );

    const overrideEngineId = this._entityId;
    const overrideLanguage = this.shadowRoot.getElementById("override-language").value;
    const voice = this.shadowRoot.getElementById("override-voice");
    const hasVoiceChoice = voice.tagName !== "SELECT" || voice.options.length > 0;
    const actionPending = this._overrideActionPendingId != null;
    this.shadowRoot.getElementById("set-override").disabled =
      actionPending ||
      !(
        this._overrideEngineInfo &&
        this._overrideEngineInfo.primary_available !== false &&
        this._overrideEngineInfoLanguage === overrideLanguage &&
        this._engineAvailable(overrideEngineId, this._overrideEngineInfo) &&
        hasVoiceChoice
      );
    this.shadowRoot.getElementById("clear-override").disabled = actionPending || !overrideEngineId;
  }

  refreshProvider() {
    // The wrapper remains available when the primary fails over to a backup.
    void this._overrideEngineChanged();
    if (this.shadowRoot.getElementById("engine").value === this._entityId) void this._engineChanged();
  }

  async _overrideEngineChanged() {
    this._clearOverrideMessages();
    this._invalidateOverrideAction();
    this._overrideEngineInfo = null;
    this._overrideEngineInfoLanguage = null;
    this._overrideLanguageRequestId = (this._overrideLanguageRequestId || 0) + 1;
    const requestId = (this._overrideEngineRequestId || 0) + 1;
    this._overrideEngineRequestId = requestId;
    const engineId = this._entityId;
    const setButton = this.shadowRoot.getElementById("set-override");
    setButton.disabled = true;
    if (!engineId) {
      this._syncAvailabilityControls();
      return;
    }
    try {
      const info = await this._hass.callWS({ type: "adaptive_tts/engine", engine_id: engineId });
      if (!this._requestIsCurrent("_overrideEngineRequestId", requestId, "override-engine", engineId)) return;
      this._overrideEngineInfo = info;
      const language = this.shadowRoot.getElementById("override-language");
      language.replaceChildren();
      if (!this._engineAvailable(engineId, info) || info.primary_available === false) {
        this._replaceVoiceControl("override-voice", [], true, false);
        this._showOverrideError(
          "The primary provider is currently unavailable. You can still clear an existing override.",
        );
        this._syncAvailabilityControls();
        return;
      }
      for (const item of info.supported_languages || [])
        this._appendOption(language, item, this._languageName(item));
      if (info.default_language && info.supported_languages.includes(info.default_language)) {
        language.value = info.default_language;
      }
      await this._overrideLanguageChanged();
    } catch (err) {
      if (this._requestIsCurrent("_overrideEngineRequestId", requestId, "override-engine", engineId)) {
        if (this._loading) throw err;
        this._showOverrideError(err);
        this._syncAvailabilityControls();
      }
    }
  }

  async _overrideLanguageChanged() {
    this._clearOverrideMessages();
    this._invalidateOverrideAction();
    this._overrideEngineInfo = null;
    this._overrideEngineInfoLanguage = null;
    const requestId = (this._overrideLanguageRequestId || 0) + 1;
    this._overrideLanguageRequestId = requestId;
    const engineId = this._entityId;
    const language = this.shadowRoot.getElementById("override-language").value;
    const setButton = this.shadowRoot.getElementById("set-override");
    setButton.disabled = true;
    if (!engineId || !language) {
      this._syncAvailabilityControls();
      return;
    }
    try {
      const info = await this._hass.callWS({ type: "adaptive_tts/engine", engine_id: engineId, language });
      if (!this._requestIsCurrent("_overrideLanguageRequestId", requestId, "override-language", language))
        return;
      if (this._entityId !== engineId) return;
      this._overrideEngineInfo = info;
      if (!this._engineAvailable(engineId, info) || info.primary_available === false) {
        this._replaceVoiceControl("override-voice", [], true, false);
        this._showOverrideError(
          "The primary provider is currently unavailable. You can still clear an existing override.",
        );
        this._syncAvailabilityControls();
        return;
      }
      this._overrideEngineInfoLanguage = language;
      const voice = this._replaceVoiceControl("override-voice", info.voices, info.voices_enumerated, false);
      if (info.voices_enumerated && voice.options.length === 0) {
        this._showOverrideError("The wrapped TTS provider exposes no selectable voices for this language.");
      }
      this._syncAvailabilityControls();
    } catch (err) {
      if (this._requestIsCurrent("_overrideLanguageRequestId", requestId, "override-language", language)) {
        if (this._loading) throw err;
        this._showOverrideError(err);
        this._syncAvailabilityControls();
      }
    }
  }

  _replaceVoiceControl(id, voices, voicesEnumerated, includeDefault) {
    const current = this.shadowRoot.getElementById(id);
    const control = document.createElement(voicesEnumerated ? "select" : "input");
    control.id = id;
    if (voicesEnumerated) {
      if (includeDefault) this._appendOption(control, "", "Provider default");
      for (const item of voices) this._appendOption(control, item.voice_id, item.name);
    } else {
      control.type = "text";
      control.placeholder = includeDefault ? "Provider default or voice ID" : "Provider voice ID";
    }
    if (id === "voice") {
      control.addEventListener("input", () => this._invalidateGeneration());
      control.addEventListener("change", () => this._invalidateGeneration());
    }
    current.replaceWith(control);
    return control;
  }

  async _setOverride() {
    this._clearOverrideMessages();
    const context = {
      entityId: this._entityId,
      language: this.shadowRoot.getElementById("override-language").value,
      voice: this.shadowRoot.getElementById("override-voice").value.trim(),
      duration: this.shadowRoot.getElementById("override-duration").value,
    };
    const requestId = (this._overrideActionRequestId || 0) + 1;
    this._overrideActionRequestId = requestId;
    this._overrideActionPendingId = requestId;
    this._syncAvailabilityControls();
    try {
      if (!context.entityId || !context.language || !context.voice) {
        throw new Error("Choose an Adaptive TTS entity, language, and voice first.");
      }
      if (!this._engineAvailable(context.entityId, this._overrideEngineInfo)) {
        throw new Error("The selected Adaptive TTS entity is currently unavailable.");
      }
      if (!this._overrideEngineInfo || this._overrideEngineInfoLanguage !== context.language) {
        throw new Error("Voice details are still loading. Try again in a moment.");
      }
      if (context.duration === "until")
        context.until = this.shadowRoot.getElementById("override-until").value;
      const until = new Date(context.until);
      if (context.duration === "until" && !(until.getTime() > Date.now()))
        throw new Error("Choose a future date and time.");
      if (context.duration === "next_request") {
        const field = this.shadowRoot.getElementById("expires-in");
        context.expiry = field?.value;
        if (field?.validity && !field.validity.valid)
          throw new Error("Enter a whole number of seconds from 1 to 86400, or leave expiry blank.");
      }
      await this._hass.callService("adaptive_tts", "set_voice_override", {
        entity_id: context.entityId,
        language: context.language,
        voice: context.voice,
        duration: context.duration,
        ...(context.expiry ? { expires_in: Number(context.expiry) } : {}),
        ...(context.duration === "until" ? { until: until.toISOString() } : {}),
      });
      if (!this._overrideActionIsCurrent(requestId, context)) return;
      this.dispatchEvent?.(new CustomEvent("override-changed"));
      const durationLabel =
        context.duration === "next_request"
          ? "for the next TTS request"
          : context.duration === "until"
            ? "until " + until.toLocaleString()
            : "until changed again";
      this.shadowRoot.getElementById("override-success").textContent = `Voice override set ${durationLabel}.`;
    } catch (err) {
      if (this._overrideActionIsCurrent(requestId, context)) this._showOverrideError(err);
    } finally {
      if (this._overrideActionPendingId === requestId) this._overrideActionPendingId = null;
      this._syncAvailabilityControls();
    }
  }

  async _clearOverride() {
    this._clearOverrideMessages();
    const context = {
      entityId: this._entityId,
      scope: this.shadowRoot.getElementById("override-scope")?.value,
    };
    const requestId = (this._overrideActionRequestId || 0) + 1;
    this._overrideActionRequestId = requestId;
    this._overrideActionPendingId = requestId;
    this._syncAvailabilityControls();
    try {
      if (!context.entityId) throw new Error("Choose an Adaptive TTS entity first.");
      await this._hass.callService("adaptive_tts", "clear_voice_override", {
        entity_id: context.entityId,
        scope: context.scope || "all",
      });
      if (!this._overrideActionIsCurrent(requestId, context)) return;
      this.dispatchEvent?.(new CustomEvent("override-changed"));
      this.shadowRoot.getElementById("override-success").textContent = "Voice override cleared.";
    } catch (err) {
      if (this._overrideActionIsCurrent(requestId, context)) this._showOverrideError(err);
    } finally {
      if (this._overrideActionPendingId === requestId) this._overrideActionPendingId = null;
      this._syncAvailabilityControls();
    }
  }

  async _pipelineChanged() {
    const pipelineId = this.shadowRoot.getElementById("pipeline").value;
    const pipeline = this._data?.pipelines.find((item) => item.id === pipelineId);
    if (!pipeline) return;
    if (!pipeline.tts_engine || !this._data.engines.some((item) => item.engine_id === pipeline.tts_engine)) {
      this._showError("The selected pipeline does not have an available TTS entity.");
      return;
    }
    this.shadowRoot.getElementById("engine").value = pipeline.tts_engine;
    await this._engineChanged(pipeline.tts_language, pipeline.tts_voice);
  }

  async _engineChanged(preferredLanguage, preferredVoice) {
    this._clearError();
    this._invalidateGeneration();
    this._engineInfo = null;
    this._engineInfoLanguage = null;
    this._languageRequestId = (this._languageRequestId || 0) + 1;
    const requestId = (this._engineRequestId || 0) + 1;
    this._engineRequestId = requestId;
    const engineId = this.shadowRoot.getElementById("engine").value;
    this.shadowRoot.getElementById("generate").disabled = true;
    if (!engineId) return;
    try {
      const info = await this._hass.callWS({ type: "adaptive_tts/engine", engine_id: engineId });
      if (!this._requestIsCurrent("_engineRequestId", requestId, "engine", engineId)) return;
      this._engineInfo = info;
      const language = this.shadowRoot.getElementById("language");
      language.replaceChildren();
      if (!this._engineAvailable(engineId, info)) {
        this._replaceVoiceControl("voice", [], true, true);
        this.shadowRoot.getElementById("options").replaceChildren();
        this._showError("The selected TTS entity is currently unavailable.");
        this._syncAvailabilityControls();
        return;
      }
      for (const item of info.supported_languages || [])
        this._appendOption(language, item, this._languageName(item));
      const requested = preferredLanguage || info.default_language;
      if (requested && info.supported_languages.includes(requested)) language.value = requested;
      await this._languageChanged(preferredVoice);
    } catch (err) {
      if (this._requestIsCurrent("_engineRequestId", requestId, "engine", engineId)) {
        if (this._loading) throw err;
        this._showError(err);
        this._syncAvailabilityControls();
      }
    }
  }

  async _languageChanged(preferredVoice) {
    this._invalidateGeneration();
    this._engineInfo = null;
    this._engineInfoLanguage = null;
    const requestId = (this._languageRequestId || 0) + 1;
    this._languageRequestId = requestId;
    const engineId = this.shadowRoot.getElementById("engine").value;
    const language = this.shadowRoot.getElementById("language").value;
    const generate = this.shadowRoot.getElementById("generate");
    generate.disabled = true;
    if (!engineId || !language) return;
    try {
      const info = await this._hass.callWS({ type: "adaptive_tts/engine", engine_id: engineId, language });
      if (!this._requestIsCurrent("_languageRequestId", requestId, "language", language)) return;
      if (this.shadowRoot.getElementById("engine").value !== engineId) return;
      this._engineInfo = info;
      if (!this._engineAvailable(engineId, info)) {
        this._replaceVoiceControl("voice", [], true, true);
        this.shadowRoot.getElementById("options").replaceChildren();
        this._showError("The selected TTS entity is currently unavailable.");
        this._syncAvailabilityControls();
        return;
      }
      this._engineInfoLanguage = language;
      const voice = this._replaceVoiceControl("voice", info.voices, info.voices_enumerated, true);
      const defaultVoice = preferredVoice || (info.is_adaptive ? "" : info.default_options?.voice);
      if (defaultVoice) {
        if (voice.tagName === "SELECT") {
          if ([...voice.options].some((item) => item.value === defaultVoice)) voice.value = defaultVoice;
        } else {
          voice.value = defaultVoice;
        }
      }
      this.shadowRoot.getElementById("voice-label").style.display = (info.supported_options || []).includes(
        "voice",
      )
        ? "flex"
        : "none";
      this._renderOptionInputs();
      this._syncAvailabilityControls();
    } catch (err) {
      if (this._requestIsCurrent("_languageRequestId", requestId, "language", language)) {
        if (this._loading) throw err;
        this._showError(err);
        this._syncAvailabilityControls();
      }
    }
  }

  _renderOptionInputs() {
    const container = this.shadowRoot.getElementById("options");
    container.replaceChildren();
    for (const name of (this._engineInfo.supported_options || []).filter((item) => item !== "voice")) {
      const label = document.createElement("label");
      label.textContent = name;
      const defaultValue = this._engineInfo.default_options?.[name];
      let input;
      if (typeof defaultValue === "boolean") {
        input = document.createElement("select");
        this._appendOption(input, "true", "True");
        this._appendOption(input, "false", "False");
        input.value = String(defaultValue);
        input.dataset.optionType = "boolean";
      } else if (typeof defaultValue === "number") {
        input = document.createElement("input");
        input.type = "number";
        input.step = "any";
        input.value = String(defaultValue);
        input.dataset.optionType = "number";
      } else if (defaultValue !== null && typeof defaultValue === "object") {
        input = document.createElement("textarea");
        input.className = "option-json";
        input.value = JSON.stringify(defaultValue);
        input.dataset.optionType = "json";
      } else {
        input = document.createElement("input");
        input.type = "text";
        input.value = defaultValue ?? "";
        input.placeholder = "Provider default";
        input.dataset.optionType = "string";
      }
      input.dataset.option = name;
      input.addEventListener("input", () => this._invalidateGeneration());
      input.addEventListener("change", () => this._invalidateGeneration());
      label.append(input);
      container.append(label);
    }
  }

  _readOptionInput(input) {
    if (input.value === "") return undefined;
    if (input.dataset.optionType === "boolean") return input.value === "true";
    if (input.dataset.optionType === "number") {
      const value = Number(input.value);
      if (!Number.isFinite(value)) throw new Error(`${input.dataset.option} must be a number.`);
      return value;
    }
    if (input.dataset.optionType === "json") {
      try {
        return JSON.parse(input.value);
      } catch {
        throw new Error(`${input.dataset.option} must contain valid JSON.`);
      }
    }
    return input.value;
  }

  async _generate() {
    this._clearError();
    this._clearResult();
    const button = this.shadowRoot.getElementById("generate");
    button.disabled = true;
    const requestId = (this._generationRequestId || 0) + 1;
    this._generationRequestId = requestId;
    this._generationPendingId = requestId;
    const engineId = this.shadowRoot.getElementById("engine").value;
    const language = this.shadowRoot.getElementById("language").value;
    const fingerprint = this._generationFingerprint();
    try {
      if (!this._engineInfo || this._engineInfoLanguage !== language) {
        throw new Error("Provider details are still loading. Try again in a moment.");
      }
      if (!this._engineAvailable(engineId, this._engineInfo)) {
        throw new Error("The selected TTS entity is currently unavailable.");
      }
      const options = {};
      if (this._engineInfo.supported_options?.includes("voice")) {
        const voice = this.shadowRoot.getElementById("voice").value.trim();
        if (voice) options.voice = voice;
      }
      for (const input of this.shadowRoot.querySelectorAll("[data-option]")) {
        const value = this._readOptionInput(input);
        if (value !== undefined) options[input.dataset.option] = value;
      }
      const result = await this._hass.callWS({
        type: "adaptive_tts/generate",
        engine_id: engineId,
        language,
        options,
        message: this.shadowRoot.getElementById("message").value,
      });
      if (!this._generationIsCurrent(requestId, fingerprint)) return;
      const audio = this.shadowRoot.getElementById("audio");
      audio.src = result.url;
      audio.load();
      this.shadowRoot.getElementById("used-engine").textContent = result.engine_id;
      this.shadowRoot.getElementById("used-underlying").textContent = result.underlying_entity_id;
      this.shadowRoot.getElementById("used-language").textContent = result.language;
      this.shadowRoot.getElementById("used-options").textContent = JSON.stringify(result.options);
      this.shadowRoot.getElementById("result").style.display = "block";
    } catch (err) {
      if (this._generationIsCurrent(requestId, fingerprint)) {
        this._clearResult();
        this._showError(err);
      }
    } finally {
      if (this._generationPendingId === requestId) {
        this._generationPendingId = null;
        this._syncAvailabilityControls();
      }
    }
  }

  _clearResult() {
    const result = this.shadowRoot.getElementById("result");
    result.style.display = "none";
    const audio = this.shadowRoot.getElementById("audio");
    audio.pause();
    audio.removeAttribute("src");
    for (const id of ["used-engine", "used-underlying", "used-language", "used-options"]) {
      this.shadowRoot.getElementById(id).textContent = "";
    }
  }

  _audioFailed() {
    if (this.shadowRoot.getElementById("result").style.display === "none") return;
    this._clearResult();
    this._showError(
      "Preview audio could not be retrieved. Check the Home Assistant logs for the provider error.",
    );
  }

  _clearOverrideMessages() {
    this.shadowRoot.getElementById("override-error").textContent = "";
    this.shadowRoot.getElementById("override-success").textContent = "";
  }

  _showOverrideError(err) {
    this.shadowRoot.getElementById("override-error").textContent = err?.message || String(err);
  }

  _clearError() {
    this.shadowRoot.getElementById("error").textContent = "";
  }
  _showError(err) {
    this.shadowRoot.getElementById("error").textContent = err?.message || String(err);
  }
}

customElements.define("adaptive-tts-panel", AdaptiveTtsPanel);
