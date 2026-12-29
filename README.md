# Adaptive TTS

Adaptive TTS gives Home Assistant a single speech entity that can choose a
voice at request time. For example, an Assist pipeline can use its usual voice
during the day, a softer English voice after bedtime, and the original German
voice for German replies. A local provider such as Piper can take over if the
primary provider fails.

The integration uses the text that Home Assistant supplies. It does not change
the conversation, translate the message, adjust volume or choose speakers.

[Install](#install-and-configure) · [Upgrade to 2.4.0](#upgrading-from-214) ·
[Rules](#conditional-voice-routing) · [Overrides](#voice-overrides) ·
[Dashboards](#dashboards-and-automations) · [Backup](#provider-failure-and-recovery) ·
[Preview](#speech-preview-and-caching)

## Upgrading from 2.1.4

Update Adaptive TTS in HACS and restart Home Assistant. For manual installs,
replace the `custom_components/adaptive_tts` folder before restarting. Refresh
your browser if the previous panel is still open.

Keep your existing entities, Assist pipelines and automations. Saved rules
and **Until changed again** overrides carry over automatically. Restarting
clears pending **Next TTS request** overrides.

- Open **Settings → Devices & services → Adaptive TTS → Configure** and check
  recent edits. Version 2.1.4 could report a successful save while keeping
  older rules. Reapply any missing changes.
- Check rules with disabled conditions. Home Assistant ignores those conditions,
  so a rule with every condition disabled can still run. Disable the whole
  rule to switch it off.
- Existing rules still match any incoming language. For multilingual Assist,
  [add a filter](#conditional-voice-routing) to each language-specific rule.

[Read the 2.4.0 release notes](https://github.com/conorod1992/adaptive-tts/releases/tag/2.4.0)

## Install and configure

Requires Home Assistant **2026.8.0 or later** and at least one working `tts.*`
entity.

1. In HACS, open **Integrations → Custom repositories**. Add
   `https://github.com/conorod1992/adaptive-tts` as an **Integration**.
2. Install **Adaptive TTS** and restart Home Assistant. For manual installation,
   copy `custom_components/adaptive_tts` into the matching directory under your
   Home Assistant configuration and restart.
3. Go to **Settings → Devices & services → Add integration → Adaptive TTS**.
   Give the wrapper a name, choose a primary TTS provider and optionally choose
   a different backup. Adaptive TTS entities cannot wrap each other.
4. Choose the resulting entity, for example `tts.bedroom`, as your Assist
   pipeline's TTS engine or target it in `tts.speak`. Set the normal language
   and voice in your pipeline as usual.

An administrator can open **Configure** on the integration entry to go directly
to that entity's panel. The picker at the top controls the rules, overrides and
preview together. **Menu** opens the Home Assistant sidebar. **Back** returns
to the integration. Use **Reload settings** to fetch changes made elsewhere.

Expand **Speech providers** to change the primary or backup and use **Save
routing rules** to apply the settings together. Changing the primary clears
its provider-specific overrides and keeps the rules. Check that the voice IDs,
speed and style are supported by the new provider. When a registered provider
is renamed, Adaptive TTS follows its registry identity.

## Which voice will I hear?

The panel shows the selection for a request using the default language with
no caller-supplied voice. It also shows both override slots and the last
synthesis, which may have used a different language, a requested voice or the
backup provider. Playing cached audio does not run synthesis again.

| Priority | Selection |
| --- | --- |
| 1 | Pending **Next TTS request** override |
| 2 | **Until changed again** override or an unexpired **Until a date and time** override |
| 3 | First eligible rule in the saved order |
| 4 | Voice requested by the pipeline or automation, then provider defaults |

A next-request override is shared by all callers using that Adaptive TTS
entity. Use separate entities if different rooms or conversations need
independent overrides. A single `tts.speak` action with multiple players
shares one audio stream. Two separate actions are two requests.

## Conditional voice routing

### Use a softer English voice at night

Open **Configure**, select the destination entity and choose **+ Add rule**.
Name it `English bedtime`. Under **Conditions**, add a **Time** condition
with both limits below. Start with speed and style blank unless your provider
supports those options.

| Setting | Example | Effect |
| --- | --- | --- |
| When the incoming language is | `en` | Applies to English variants. Use `en-GB` to match only British English, or leave blank for any language. |
| Speak in | `en-GB` | Uses the chosen output locale. **Incoming language** keeps the request locale. |
| Voice | A soft voice listed for that locale | A provider that accepts voice IDs without listing voices offers a text field. |
| Skip when a voice was requested | On | Lets an explicit pipeline or automation voice bypass this rule. Other rules can still match. |
| Speed and style | `0.85` and `calm` | Optional provider-specific values. Only use values supported by the provider. |
| Conditions | A time condition after 22:00 and before 07:00 | Uses Home Assistant's native condition editor. |

New rules initially match the selected output language family. Existing rules
without a language filter continue to match any input language. The output
language changes how the provider reads text. It does not translate it.

All enabled top-level conditions must match. Use Home Assistant's AND, OR
and NOT groups for more complex rules. For example, add a state condition
for `input_boolean.bedtime` equal to `on` to require both the time window
and your bedtime switch. Disabled conditions are ignored.

**Test conditions** checks the unsaved conditions and priority against current
Home Assistant state. It does not synthesize speech, check provider acceptance
or consume an override. **Save routing rules** validates changes and replaces
the live rules without reloading the speech entity for rule-only edits.

With just the time condition, this rule first and no override or requested
voice, an English request at 23:00 uses the soft voice. A German request
skips the rule. If your Assist pipeline already
specifies a voice, turn off **Skip when a voice was requested** to let the
bedtime rule take priority.

To try the opposite, leave the checkbox on and run this action in
**Developer tools → Actions** in YAML mode. Replace the entity IDs and
`my_announcement_voice` with values from your setup. The explicit voice
bypasses this rule. Other eligible rules and manual overrides still apply.

```yaml
action: tts.speak
target:
  entity_id: tts.bedroom
data:
  media_player_entity_id: media_player.bedside_left
  message: "The front door is locked."
  language: en-GB
  options:
    voice: "my_announcement_voice"
```

### Copy rules between rooms

1. Save the rules on **Bedroom**, then select **Kitchen** at the top.
2. Choose **Bedroom** under **Copy rules from** and click **Append rules**.
   This adds independent copies after Kitchen’s existing rules. The limit
   is 50 rules per entity.
3. Check voice IDs, languages and room-specific conditions. A copied bedroom
   motion condition still watches the bedroom until you change its target.
4. Collapse rules and use the arrows to put specific rules above broad ones.
   Choose **Save routing rules**. Later edits to Bedroom leave Kitchen alone.

### Protect your edits

You can save rule edits while the provider is offline. An unavailable voice
keeps its ID until you choose a replacement. **Test conditions** still works
for other rules if a higher-priority rule references a deleted device.

If validation fails, the draft stays open. Editing while a save is in progress
leaves the newer changes unsaved. If another tab changed the rules or
providers, a stale save is rejected. Review or copy your edits before reloading.
The panel warns before discarding changes on entity switches, panel navigation
and page unload where the browser supports it.

## Voice overrides

The **Voice override** section and the following actions use the same state.
Both actions support individual Adaptive TTS entities, multiple entities or
Home Assistant area targets. Each targeted wrapper must support the requested
language and voice. Use the actual provider voice ID in automations.

In **Configure → Voice override**, choose a duration, language and voice.
If the provider accepts voice IDs without listing voices, enter the ID.
For a timed override, select a future date and time. Click **Set voice override**.
To remove one, choose **Next request only**, **Persistent or timed only**
or **All overrides** under **Clear**, then click **Clear override**.

The examples use sample entity and voice IDs. Substitute your own. For
single actions use **Developer tools → Actions** in YAML mode. For the
two-step script below use a new script’s YAML editor.

### Whisper for one announcement

```yaml
sequence:
  - action: adaptive_tts.set_voice_override
    target:
      entity_id: tts.bedroom
    data:
      language: en-GB
      voice: "en-GB-RyanNeural:whispering"
      duration: next_request
  - action: tts.speak
    target:
      entity_id: tts.bedroom
    data:
      media_player_entity_id:
        - media_player.bedside_left
        - media_player.bedside_right
      message: "The front door is locked."
```

`next_request` is the default duration. The next synthesis attempt claims the
override once, including a failed attempt or an Adaptive TTS preview. It is
kept in memory and expires on entry reload or restart. Already-started audio
cannot change voice midway through a reply.

For an Assist reply, use the first action alone in a script that Assist
can call. The pipeline must use the same Adaptive TTS entity. If Assist
sets the override before it starts generating speech, the current reply
uses the chosen voice. Other callers can claim it first on a shared entity.

### Keep a voice until 07:00

Assign the **Adaptive TTS entity** to the bedroom area. Assigning only the
speakers won’t target it. This example selects the next 07:00 in Home
Assistant’s time zone, including when you run it after midnight.

```yaml
action: adaptive_tts.set_voice_override
target:
  area_id: bedroom
data:
  language: en-GB
  voice: "en-GB-RyanNeural:whispering"
  duration: until
  until: >-
    {{ (today_at("07:00") + timedelta(days=1 if now() >= today_at("07:00") else 0)).isoformat() }}
```

Use a future date and time. The panel converts the browser's local time to an
absolute timestamp. A Home Assistant action without a time zone uses Home
Assistant's local time. For an indefinite override use `duration: until_changed`
and omit `until`.

Timed and indefinite overrides share one persistent slot. Replacing it removes
the previous setting. Both survive a restart and resume after a temporary
provider outage. A one-shot override can sit on top of either.

### Clear one or both overrides

```yaml
action: adaptive_tts.clear_voice_override
target:
  entity_id: tts.bedroom
data:
  scope: persistent
```

This clears a timed or indefinite override and keeps the pending next
request. Use `scope: next_request` to cancel just the next request or
`scope: all` (the default) to clear both. To clear an area, replace
`entity_id: tts.bedroom` with `area_id: bedroom`. Saved rules stay intact.

## Dashboards and automations

Each wrapper also creates two entities. The exact entity IDs depend on its name
and your entity registry.

- **Active voice** (for example `sensor.bedroom_active_voice`) shows the
  predicted voice for a default request. Attributes include `provider`,
  `language`, `reason`, `rule`, `next_request`, `persistent`, `suspended`,
  `rule_errors` and `last`. Home Assistant condition listeners update the
  sensor, with a 30-second fallback for conditions that require polling.
  Speech always evaluates the conditions at request time.
- **Voice** (for example `select.bedroom_voice`) lists language and voice ID
  pairs. Selecting a voice sets an indefinite override. **Automatic** clears
  only the persistent slot. A pending one-shot still takes priority. For a
  provider that cannot list voices, enter the ID in the panel or action.

### Put the controls on a dashboard

Find the actual sensor and select IDs under **Settings → Devices & services
→ Entities** by filtering for Adaptive TTS. Edit a dashboard, add a
**Manual** card and paste this YAML with your IDs.

```yaml
type: entities
title: Bedroom speech
entities:
  - entity: sensor.bedroom_active_voice
    name: Next default voice
  - type: attribute
    entity: sensor.bedroom_active_voice
    attribute: reason
    name: Why this voice
  - entity: select.bedroom_voice
    name: Persistent voice
```

For example, choose a voice in the dropdown and watch the reason change
to **Persistent override**. If a next-request override is pending, it wins
once before the persistent voice takes over.

### Use the dashboard entities in automations

To return to normal routing each morning, use a time trigger at 07:00 and
this action. To choose a voice instead, replace `Automatic` with the exact
dropdown label, including the language and separator. The dropdown label
differs from the raw voice ID used by `adaptive_tts.set_voice_override`.

```yaml
action: select.select_option
target:
  entity_id: select.bedroom_voice
data:
  option: "Automatic"
```

To check whether the last synthesis used Piper, try this in **Developer
tools → Template** or as an automation’s template condition. Replace
`tts.piper` with your backup’s entity ID. Before the first synthesis the
expression returns false. Cached playback leaves the last result unchanged.

```jinja
{{ (state_attr('sensor.bedroom_active_voice', 'last') or {}).get('provider') == 'tts.piper' }}
```

## Provider failure and recovery

**Backup is optional.** Enabling it allows the backup provider to receive the
message text. Account requirements, usage limits and costs apply to each
provider, including retries and previews.

### Add Piper as a backup

1. Set up Piper in Home Assistant and confirm its TTS entity can speak the
   languages you use. For example, try an English voice on `tts.piper`.
2. Open **Configure** for `tts.bedroom` and expand **Speech providers**.
   Keep your cloud voice provider as **Primary provider** and choose
   `tts.piper` as **Backup provider**. Click **Save routing rules**.
3. Use [Speech preview](#speech-preview-and-caching) to try Piper directly.
   This checks the voice and language. To test automatic recovery in a test
   setup, make the primary unavailable, preview a new sentence through
   `tts.bedroom` and check the reported provider. Restore the primary and
   try another sentence to confirm it takes over again.
4. To disable backup, select **None** and save. Provider changes reload the
   entry, so set any next-request override after saving.

### What happens when speech fails

- A broken condition or removed rule voice is skipped. Healthy rules still
  work. The original settings remain available for editing.
- If an automatic rule passes validation but synthesis fails, Adaptive TTS
  retries once with ordinary pipeline settings. A manual override is never
  deleted because a particular message failed or produced no audio.
- A persistent voice the provider explicitly stops listing is suspended.
  Routing continues and the override can resume when the voice returns.
  Temporary errors reading metadata are not evidence of removal.
- If the primary is unavailable or fails to synthesize, a configured backup
  uses its own defaults. It tries the incoming language, then another locale
  of the same language. Primary voice IDs, speed and style are not forwarded.
  A provider that cannot speak the language is skipped. **A backup or normal
  retry may sound different, including speaking at normal intensity.**
- Failover stops when the first non-empty audio chunk arrives. Mid-stream
  failures propagate without replaying the beginning. Streaming retries also
  stop if input fails or the replay buffer exceeds 65,536 characters or
  4,096 fragments.

Check **Settings → System → Repairs** for missing providers, invalid rules or
a suspended persistent override. Open **Configure** to repair or disable the
affected item. Rule changes, provider recovery and successful retries refresh
these notices. Integration diagnostics include routing counts, selection and
provider details. They omit spoken messages and raw condition definitions.

## Speech preview and caching

1. Save your rule changes. In **Speech preview**, choose a related **Assist
   pipeline** to load its settings or leave **Direct TTS selection** selected.
2. Under **Preview through**, pick the primary or backup to hear it directly.
   Choose a language, enter a short sentence and click **Generate**. Direct
   previews bypass the rules and preserve pending overrides.
3. Choose the Adaptive TTS entity and generate the same sentence to hear
   saved routing. **This consumes a pending next-request override.** Check
   the provider, language and options in **Generated preview** to see what
   actually ran. You can edit the text and generate another preview.

Preview audio uses Home Assistant's temporary in-memory TTS stream and
short-lived playback URL. Setting the same persistent voice again can reuse
cached speech for matching requests.

Adaptive TTS reports the provider's streaming capability to Assist. Providers
that need complete text can use Home Assistant's ordinary audio cache, including
long replies. Adaptive TTS chooses the voice when Home Assistant looks up
the completed text in the cache or starts generating streamed audio. A later
voice change applies to a future request.

## Development and verification

Use a fresh Python 3.14 environment and Node.js 24. From the repository root,
run the following commands for stable Home Assistant.

```bash
python -m pip install -r requirements_test.txt
python -m pip install --upgrade -c requirements_test_constraints.txt homeassistant
python scripts/install_real_ha_component_requirements.py
python -m playwright install --with-deps chromium --only-shell
python -m scripts.run_real_ha_tests tests tests_real_ha
python -m ruff check .
python -m ruff format --check .
node --test tests/*.test.mjs
npm install
npx playwright install --with-deps chromium
npm run test:browser
```

The pytest helper declares exact versions of an older Core and some of its
dependencies. Pip reports those conflicts when installing the current Core.
Apply the test constraint during both installs to keep the Bluetooth fixture
compatible. The launcher initializes Home Assistant's dependency aliases before
pytest loads HTTP plugins. The Validate workflow also runs the unit and
acceptance suites against Home Assistant's `dev` branch.

The browser harness covers delayed and failed responses, switching entities
and saving drafts. The live test uses Home Assistant's own frontend, native
conditions and authenticated WebSocket API. The speech tests use deterministic
providers, including an Assist turn that sets its own voice and a multi-player
announcement. For hardware verification, try a normal and overridden sentence
on your providers, play an announcement to two speakers and confirm a local
backup takes over with the primary disconnected.

## License

Adaptive TTS is available under the [MIT License](LICENSE).
