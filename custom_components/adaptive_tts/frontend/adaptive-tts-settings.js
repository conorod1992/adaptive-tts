// The form owns its own draft. Metadata updates must not reset unsaved values.
export function languageName(code, locale) {
  try {
    const name = new Intl.DisplayNames([locale || "en"], { type: "language" }).of(code.replaceAll("_", "-"));
    if (name && name !== code) return name + " (" + code + ")";
  } catch {
    /* Provider-specific codes may not be valid locales. */
  }
  return code;
}

export const settingsFields = `
  <div class="settings">
    <label class="field">First audio timeout (seconds)
      <input id="audio-timeout" type="number" min="1" max="120" required>
      <span class="help">Applies only when another voice or provider can take over. The timer pauses for needed input. Non-streaming rule voices get four times this limit when only the same provider can retry.</span>
    </label>
    <label class="field">If a manual override fails
      <select id="override-failure">
        <option value="continue">Try the normal voice, then backup</option>
        <option value="require_voice">Require the selected voice</option>
      </select>
      <span class="help">A fallback may speak at normal volume. Require the selected voice to stay silent if it fails.</span>
    </label>
  </div>
  <div id="backup-settings">
    <h3>Backup voices</h3>
    <p class="help">Choose a voice for each language the backup uses. Other languages use the provider default.</p>
    <div class="settings">
      <label class="field">Backup language<select id="backup-language"></select></label>
      <label class="field">Backup voice<span id="backup-control"></span></label>
    </div>
    <p class="help" id="backup-summary"></p>
  </div>
  <h3>Dashboard voice dropdown</h3>
  <p class="help">Choose which languages to list. Leave all unchecked to show every language. This only changes the dashboard choices.</p>
  <p class="warn" id="filter-warning"></p>
  <div id="select-languages" role="group" aria-label="Dashboard languages"></div>
  <label><input id="voice-ids" type="checkbox"> Use voice IDs instead of names for existing automations</label>`;

export class SpeechSettings {
  constructor(root, locale, changed, catalog) {
    this.el = (id) => root.getElementById(id);
    this.label = (code) => languageName(code, locale());
    this.changed = changed;
    this.catalog = catalog;
    for (const id of ["audio-timeout", "override-failure", "voice-ids", "select-languages"]) {
      this.el(id).oninput = () => changed();
    }
    this.el("backup-language").onchange = () => void this.renderVoice();
  }

  load(settings, primary, backup) {
    this.base = structuredClone(settings);
    this.el("speech-settings").hidden = !settings;
    this.el("audio-timeout").value = settings?.first_audio_timeout ?? 15;
    this.el("override-failure").value = settings?.override_failure || "continue";
    this.el("voice-ids").checked = Boolean(settings?.use_voice_ids);
    this.languages = new Set(settings?.select_languages || []);
    this.voices = new Map([[backup?.engine_id, new Map(Object.entries(settings?.backup_voices || {}))]]);
    this.renderLanguages(primary);
    this.renderBackup(backup);
  }

  renderLanguages(primary) {
    const container = this.el("select-languages");
    const available = primary.supported_languages || [];
    const warn = () =>
      (this.el("filter-warning").textContent =
        available.length && this.languages.size && !available.some((code) => this.languages.has(code))
          ? "No selected language matches this provider. The dropdown will show all available languages."
          : "");
    warn();
    const languages = new Set([...available, ...this.languages]);
    container.replaceChildren();
    for (const code of languages) {
      const field = document.createElement("label");
      const check = document.createElement("input");
      check.type = "checkbox";
      check.value = code;
      check.checked = this.languages.has(code);
      check.oninput = () => {
        if (check.checked) this.languages.add(code);
        else this.languages.delete(code);
        warn();
      };
      field.append(check, this.label(code));
      container.append(field);
    }
    if (!languages.size) container.textContent = "No languages listed by the provider.";
  }

  renderBackup(backup) {
    this.ticket = Symbol();
    this.backup = backup?.engine_id;
    this.el("backup-settings").hidden = !this.backup;
    if (!this.backup) return;
    if (!this.voices.has(this.backup)) this.voices.set(this.backup, new Map());
    const select = this.el("backup-language");
    const previous = select.value;
    const languages = new Set([
      ...(backup.supported_languages || []),
      ...this.voices.get(this.backup).keys(),
    ]);
    select.replaceChildren();
    for (const code of languages) select.append(new Option(this.label(code), code));
    if (languages.has(previous)) select.value = previous;
    else if (languages.has(backup.default_language)) select.value = backup.default_language;
    void this.renderVoice();
  }

  async renderVoice() {
    const ticket = (this.ticket = Symbol());
    const host = this.el("backup-control");
    const language = this.el("backup-language").value;
    const choices = this.voices.get(this.backup);
    const summarize = () => {
      this.el("backup-summary").textContent = Array.from(choices, ([code, id]) => code + " · " + id).join(
        " / ",
      );
    };
    summarize();
    if (!language) {
      host.textContent = "No languages available. The backup will use its default voice.";
      return;
    }
    host.textContent = "Loading voices…";
    const info = await this.catalog(this.backup, language);
    if (this.ticket !== ticket) return;
    const selected = choices.get(language) || "";
    const voices = info?.voices || [];
    const field = document.createElement(voices.length ? "select" : "input");
    field.id = "backup-voice";
    if (voices.length) {
      field.append(new Option("Provider default", ""));
      for (const voice of voices) field.append(new Option(voice.name || voice.voice_id, voice.voice_id));
      if (selected && !voices.some((voice) => voice.voice_id === selected))
        field.append(new Option(selected + " — unavailable", selected));
    } else {
      field.type = "text";
      field.maxLength = 255;
      field.placeholder = "Voice ID or blank for default";
    }
    field.value = selected;
    field.oninput = () => {
      const id = field.value.trim();
      if (id) choices.set(language, id);
      else choices.delete(language);
      summarize();
      this.changed();
    };
    host.replaceChildren(field);
  }

  payload() {
    // Older servers omit settings. Never overwrite them using guessed defaults.
    if (!this.base) return {};
    const timeout = this.el("audio-timeout");
    if (!timeout.checkValidity())
      throw new Error("Set the first audio timeout to a whole number from 1 to 120 seconds.");
    return {
      base_settings: this.base,
      settings: {
        first_audio_timeout: timeout.valueAsNumber,
        override_failure: this.el("override-failure").value,
        use_voice_ids: this.el("voice-ids").checked,
        select_languages: [...this.languages],
        backup_voices: Object.fromEntries(this.voices.get(this.backup) || []),
      },
    };
  }
}
