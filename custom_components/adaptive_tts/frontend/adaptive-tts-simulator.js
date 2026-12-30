import { languageName } from "./adaptive-tts-settings.js";

export const simulatorFields = `
  <details id="simulator">
    <summary>Which voice would I hear?</summary>
    <p class="help">Check saved rules against current conditions. This does not play audio, consume an override or include unsaved edits.</p>
    <div class="settings">
      <label class="field">Incoming language<select id="sim-language"></select></label>
      <label class="field">Requested voice ID
        <input type="text" id="sim-requested" list="sim-requested-list" maxlength="255" placeholder="Optional">
        <datalist id="sim-requested-list"></datalist>
      </label>
      <label class="field">Manual override
        <select id="sim-override">
          <option value="current">Use current overrides</option>
          <option value="none">Ignore overrides</option>
          <option value="custom">Try a different override</option>
        </select>
      </label>
    </div>
    <div class="settings" id="sim-custom" hidden>
      <label class="field">Override language<select id="sim-override-language"></select></label>
      <label class="field">Override voice ID
        <input type="text" id="sim-voice" list="sim-voice-list" maxlength="255">
        <datalist id="sim-voice-list"></datalist>
      </label>
    </div>
    <div class="tools"><button id="simulate" class="secondary">Check voice</button></div>
    <p id="sim-result" role="status"></p>
  </details>`;

export class VoiceSimulator {
  constructor(root, locale, catalog, run) {
    this.el = (id) => root.getElementById(id);
    this.label = (code) => languageName(code, locale());
    this.catalog = catalog;
    this.run = run;
    this.el("simulate").onclick = () => void this.check();
    this.el("simulator").oninput = () => this.clear();
    this.el("sim-override").onchange = () => {
      this.el("sim-custom").hidden = !this.custom;
      if (this.custom) void this.suggest(true);
    };
    this.el("sim-language").onchange = () => void this.suggest(false);
    this.el("sim-override-language").onchange = () => void this.suggest(true);
    this.el("simulator").ontoggle = () => {
      if (this.el("simulator").open) void this.suggest(false);
    };
  }

  get custom() {
    return this.el("sim-override").value === "custom";
  }

  clear() {
    this.ticket = Symbol();
    this.el("simulate").disabled = false;
    this.el("sim-result").textContent = "";
  }

  load(entity, meta) {
    this.entity = entity;
    this.el("sim-requested").value = "";
    this.el("sim-voice").value = "";
    this.el("sim-override").value = "current";
    this.el("sim-custom").hidden = true;
    this.refreshLanguages(meta, false);
  }

  refreshLanguages(meta, preserve = true) {
    this.clear();
    const languages = meta.supported_languages || [];
    for (const id of ["sim-language", "sim-override-language"]) {
      const field = this.el(id);
      const selected = field.value;
      field.replaceChildren();
      for (const code of languages) field.append(new Option(this.label(code), code));
      if (preserve && languages.includes(selected)) field.value = selected;
      else if (languages.includes(meta.default_language)) field.value = meta.default_language;
    }
    if (this.el("simulator").open) {
      void this.suggest(false);
      if (this.custom) void this.suggest(true);
    }
  }

  async suggest(custom) {
    const field = this.el(custom ? "sim-override-language" : "sim-language");
    const list = this.el(custom ? "sim-voice-list" : "sim-requested-list");
    const language = field.value;
    const entity = this.entity;
    list.replaceChildren();
    if (!language) return;
    const result = await this.catalog(entity, language);
    if (field.value !== language || entity !== this.entity) return;
    list.replaceChildren(...(result?.voices || []).map((voice) => new Option(voice.name, voice.voice_id)));
  }

  async check() {
    const ticket = (this.ticket = Symbol());
    const output = this.el("sim-result");
    const button = this.el("simulate");
    const describe = (item) =>
      [
        item.voice_name || item.voice || "Provider default",
        item.language && this.label(item.language),
        item.provider,
        item.reason,
        item.rule,
      ]
        .filter(Boolean)
        .join(" · ");
    const language = this.el("sim-language").value;
    const requested = this.el("sim-requested").value.trim();
    const voice = this.el("sim-voice").value.trim();
    if (!language) {
      output.textContent = "Choose an available language.";
      return;
    }
    if (this.custom && !voice) {
      output.textContent = "Choose or enter an override voice ID.";
      return;
    }
    button.disabled = true;
    output.textContent = "Checking saved rules…";
    try {
      const result = await this.run({
        type: "adaptive_tts/simulate",
        entity_id: this.entity,
        language,
        override: this.el("sim-override").value,
        ...(requested ? { requested_voice: requested } : {}),
        ...(this.custom
          ? {
              override_language: this.el("sim-override-language").value,
              override_voice: voice,
            }
          : {}),
      });
      if (this.ticket !== ticket) return;
      output.textContent = [
        ...(result.warning ? [result.warning] : []),
        describe(result.selection),
        ...(result.backup ? ["If needed · " + describe(result.backup)] : []),
        ...result.rules.map((rule) => rule.name + " — " + rule.reason),
      ].join("\n");
    } catch (error) {
      if (this.ticket === ticket) output.textContent = error?.message || "Could not check the voice.";
    } finally {
      if (this.ticket === ticket) button.disabled = false;
    }
  }
}
