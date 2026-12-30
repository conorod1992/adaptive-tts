# Adaptive TTS

Adaptive TTS gives Home Assistant a single speech entity that can choose a
voice at request time. For example, an Assist pipeline can use its usual voice
during the day, a softer English voice after bedtime, and the original German
voice for German replies. A local provider such as Piper can take over if the
primary provider fails.

The integration uses the text that Home Assistant supplies. It does not change
the conversation, translate the message, adjust volume or choose speakers.

[Install](#install-and-configure) · [Upgrade to 2.5.0](#upgrading-to-250) ·
[Check a voice](#which-voice-will-i-hear) ·
[Rules](#conditional-voice-routing) · [Overrides](#voice-overrides) ·
[Dashboards](#dashboards-and-automations) · [Backup](#provider-failure-and-recovery) ·
[Preview](#speech-preview-and-caching)

## Upgrading to 2.5.0

Update Adaptive TTS in HACS and restart Home Assistant. For manual installs,
replace the `custom_components/adaptive_tts` folder before restarting. Refresh
your browser if the previous panel is still open.

Keep your existing entities and Assist pipelines. Saved rules and unexpired
persistent overrides carry over. Restarting clears pending **Next TTS request**
overrides. Review these settings before your next announcement.

- **Quiet hours.** A failed manual voice now retries with the normal voice
  and can use the backup. If silence is preferable to a normal-volume reply,
  open **Configure → Speech providers**, set **If a manual override fails**
  to **Require the selected voice** and click **Save changes**.
- **Dashboard automations.** Existing 2.4 entries keep labels such as
  `en-US · whisper` so automations still work. New entries use names such
  as `en-US · Rachel`. To switch an existing dropdown to names, turn off
  **Use voice IDs instead of names for existing automations** under
  **Speech providers** and update any matching `select.select_option` actions.
  The active voice sensor now shows the name when available. For automations
  comparing IDs, use `state_attr('sensor.bedroom_active_voice', 'voice')`.
  The `adaptive_tts.set_voice_override` action still takes raw voice IDs.
- **OpenAI voices.** If your Home Assistant OpenAI integration uses Realtime,
  recheck voice and speed settings when moving from the older Speech API.
  The Realtime implementation tested here omits Fable, Nova and Onyx and
  limits speed to 1.5. Pick an available voice such as Alloy in your rules,
  overrides and automations. Adaptive TTS uses the installed integration.
- **Devices and areas.** Each entry groups its speech entity, active voice
  sensor and voice dropdown on one device. The device starts in the speech
  entity's existing area. Check the area on the device if you use area targets.
  Custom names and entity IDs are preserved.
- **Caching.** Home Assistant may generate an old phrase once more after the
  upgrade. New, normally cached phrases can be reused across restarts. You
  do not need to clear the Home Assistant cache.

### Upgrading from 2.1.4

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

Expand **Speech providers** to change the primary or backup and use **Save changes** to apply the settings together. Changing the primary clears
its provider-specific overrides and keeps the rules. Check that the voice IDs,
speed and style are supported by the new provider. When a registered provider
is renamed, Adaptive TTS follows its registry identity. If you recreate a
provider under the same entity ID, subsequent renames follow the new provider.
Renaming the Adaptive TTS entry updates the device and default entity names
without changing their IDs.

## Which voice will I hear?

The panel shows the selection for a request using the default language with
no caller-supplied voice. It also shows both override slots and the last
synthesis, which may have used a different language, a requested voice or the
backup provider. The panel updates even when the **Active voice** sensor is
disabled. Playing cached audio does not run synthesis again.

Expand **Which voice would I hear?** to check a particular request.

1. Select the incoming language, for example `de-DE`. To model an automation
   that specifies a voice, enter the voice ID under **Requested voice ID**.
2. Keep **Use current overrides**, choose **Ignore overrides** to check the
   rules alone, or choose **Try a different override** and supply a voice
   and language.
3. Click **Check voice**. Review the predicted provider, voice, backup if
   available, and why each rule was selected or skipped. Try changing
   `de-DE` to `en-GB` to check a language filter.

This uses saved settings and current conditions. It makes no synthesis
request and leaves both overrides intact. Use [Speech preview](#speech-preview-and-caching)
to hear the result and verify that the provider accepts the voice.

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
and your bedtime switch. Disabled conditions are ignored. When all conditions
are disabled, the panel warns that every eligible request matches. Turn off
**Enabled** on the rule itself to stop it.

**Test conditions** checks the unsaved conditions and priority against current
Home Assistant state. It does not synthesize speech, check provider acceptance
or consume an override. **Save changes** validates changes and replaces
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

For another rule in the same room, click **Duplicate**. The independent
copy appears directly below the original with a new name. Change its
conditions or language and check priority before saving. For example, copy
an English bedtime rule and change the copy to German with a German voice.

To copy all rules to a different room, follow these steps.

1. Save the rules on **Bedroom**, then select **Kitchen** at the top.
2. Choose **Bedroom** under **Copy rules from** and click **Append rules**.
   This adds independent copies after Kitchen’s existing rules. The limit
   is 50 rules per entity.
3. Check voice IDs, languages and room-specific conditions. A copied bedroom
   motion condition still watches the bedroom until you change its target.
4. Collapse rules and use the arrows to put specific rules above broad ones.
   Choose **Save changes**. Later edits to Bedroom leave Kitchen alone.

### Protect your edits

You can save rule edits while the provider is offline. An unavailable voice
keeps its ID until you choose a replacement. When a provider returns, the
voice picker refreshes without discarding edits. **Test conditions** still works
for other rules if a higher-priority rule references a deleted device.

If validation fails, the draft stays open. Editing while a save is in progress
leaves the newer changes unsaved. If another tab changed the rules, providers
or speech settings, a stale save is rejected. Review or copy your edits before reloading.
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
      expires_in: 300
  - action: tts.speak
    target:
      entity_id: tts.bedroom
    data:
      media_player_entity_id:
        - media_player.bedside_left
        - media_player.bedside_right
      message: "The front door is locked."
```

`expires_in: 300` cancels the pending whisper after five minutes if the
announcement never happens. In the panel, use **Expire after (seconds)**.
Use a whole number from 1 to 86,400 with `next_request` only. Omit the
field for no time limit.

`next_request` is the default duration. The next synthesis attempt claims the
override once, including a failed attempt or an Adaptive TTS preview. It is
kept in memory and expires on entry reload or restart. Already-started audio
cannot change voice midway through a reply.

For an Assist reply, use the first action alone in a script that Assist
can call. The pipeline must use the same Adaptive TTS entity. If Assist
sets the override before it starts generating speech, the current reply
uses the chosen voice. Other callers can claim it first on a shared entity.

### Keep a voice until 07:00

Assign the **Adaptive TTS device** to the bedroom area. Assigning only the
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

Each Adaptive TTS device groups the speech entity with two dashboard
entities. The exact entity IDs depend on its name and your entity registry.

- **Active voice** (for example `sensor.bedroom_active_voice`) shows the
  predicted voice for a default request. The panel and simulator also use
  friendly names when available. The simulator warns if the primary lists
  voices and the requested ID is missing. Attributes include `provider`,
  `language`, `reason`, `rule`, `rule_id`, `rule_position`, `rule_errors`,
  `voice`, `voice_name`, `next_request`, `persistent`, `suspended`, `blocked`,
  `backup_since`, `primary_error`, `retry_at`, `last` and `last_error`. Home
  Assistant condition listeners update the sensor, with a 30-second
  fallback for conditions that require polling.
  Speech always evaluates the conditions at request time.
- **Voice** (for example `select.bedroom_voice`) lists languages and voice
  names. Duplicate names include IDs. A voice with no name displays its ID.
  Selecting a voice sets an indefinite override. **Automatic** clears
  only the persistent slot. A pending one-shot still takes priority. For a
  provider that cannot list voices, enter the ID in the panel or action.

### Shorten the voice list

Open **Configure → Speech providers → Dashboard voice dropdown**. Check
the languages you use, for example `en-GB` and `de-DE`, then click **Save changes**.
Leave all languages unchecked to show the full list.
This filter leaves Assist, speech actions and routing rules unchanged.
If no chosen language matches a new provider, the dropdown shows all its
languages and keeps your filter for later. An active persistent voice outside the filter stays visible until cleared.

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

The panel's **Last error** and the sensor's `last_error` attribute identify
the most recent failed attempt since the entry loaded. They include the
time, provider, failure category and any recovery. A later successful
request updates `last` and leaves the previous error available for diagnosis.
The error excludes the message and raw provider exceptions. To show a short
summary in a template, use the following example.

```jinja
{% set error = state_attr('sensor.bedroom_active_voice', 'last_error') %}
{% if error %}
  {{ error.time }} · {{ error.provider }} · {{ error.reason }}
  {% if error.recovered_by %}Recovered with {{ error.recovered_by }}{% endif %}
{% else %}
  No recent speech errors
{% endif %}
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
   `tts.piper` as **Backup provider**.
3. Under **Backup voices**, choose a **Backup language**, then a **Backup
   voice**. Repeat for each language. For example, pick an English voice for
   `en-GB` and a German one for `de-DE`. For providers without a voice list,
   enter an ID. Choose **Provider default** or clear the ID to remove a choice.
   Switching backups resets the old provider's voice choices when you save.
4. Set **First audio timeout (seconds)** and click **Save changes**.
   Choose 1 to 120 seconds. The default is 15. This limit only applies if
   another distinct voice or compatible provider can take over. Adaptive TTS
   imposes no deadline on the only or final attempt. Provider and Home
   Assistant timeouts still apply.

   The timer pauses while a batch provider waits for the full text. If
   a non-streaming rule voice can only retry on the same provider, it gets
   four times the limit (60 seconds by default) before the ordinary voice
   takes over. A slow night voice gets more time, but a stalled voice can
   still fall back. Use a required manual override for quiet-only speech.

   Cloud, ElevenLabs and OpenAI Realtime can wait for more text after a
   full stop. A pause while Assist runs a tool there does not use up the
   budget. Once the sentence splitter releases text, the timer runs even
   while Assist keeps writing. Wyoming can start on the first nonblank
   chunk. Other streaming integrations get time to wait for input.
5. Use [Speech preview](#speech-preview-and-caching) to try Piper directly.
   This checks the voice and language. To test automatic recovery in a test
   setup, make the primary unavailable, preview a new sentence through
   `tts.bedroom` and check the reported provider. Restore the primary and
   try another sentence to confirm it takes over again.
6. To disable backup, select **None** and save. Provider changes reload the
   entry, so set any next-request override after saving.

### What happens when speech fails

- A broken condition or removed rule voice is skipped. Healthy rules still
  work. The original settings remain available for editing.
- If a rule or manual voice passes validation but fails before audio starts,
  Adaptive TTS normally retries with ordinary pipeline settings. If a rule
  and the caller both request the same rejected voice, it can also try the
  provider default while keeping other caller options. An unused
  pending override expires at its deadline. A claimed one is spent even if
  synthesis fails. A persistent override stays saved.
- **Require the selected voice** applies to manual overrides, including the
  dashboard dropdown. While one is active, failure stops speech without
  retrying the normal voice or sending the text to a backup. This setting
  does not prevent fallback for an automatic routing rule.
- A persistent voice the provider explicitly stops listing is suspended.
  With the default failure setting, routing continues and the override can
  resume when the voice returns.
  Temporary errors reading metadata are not evidence of removal.
- If the primary is unavailable or cannot synthesize, a configured backup
  tries the incoming language, then another locale of the same language.
  For example, an `en-US` request routed to an `en-GB` backup uses your
  `en-GB` choice. A missing or rejected backup voice falls back to the
  backup's default. Primary voice IDs, speed and style are not forwarded.
  A provider that cannot speak the language is skipped. **A backup or normal
  retry may sound different, including speaking at normal intensity.**
- If a provider fails while Assist is still writing, the retry receives
  the beginning of the reply and the rest as it arrives. Failover stops
  when the first non-empty audio chunk arrives to avoid repeating speech.
  A later interruption can leave a partial reply. Repeated provider
  interruptions count toward failover for subsequent messages. Stopping
  playback or losing the input text does not penalize the provider.
  Streaming retries also stop if input fails or the replay buffer exceeds
  65,536 characters or 4,096 fragments.

### When the backup takes over

After two consecutive primary failures, Adaptive TTS raises a Home Assistant
Repair and tries a compatible backup first for three minutes. Failures still
count if your announcements are hours apart. Each failed retry increases
the delay to 6, 12 and finally 15 minutes. A successful primary synthesis
clears the provider outage. Restarting Home Assistant or reloading the
integration resets this in-memory history. Renaming the entry preserves it.

**Timeouts have separate retry delays.** A slow news bulletin should not
divert a short doorbell alert. Two timeouts in the same category raise a
provider Repair identifying that category, even if the backup speaks.

| Input | Which retry delay applies |
| --- | --- |
| Complete text under 500 characters | Short messages |
| Complete text of 500 characters or more | Long messages |
| Live text arriving from Assist | Live replies, regardless of final length |

The category is fixed before the first attempt. Home Assistant can send
complete text to a streaming provider. It still uses the message length.
The panel's default selection and **Check voice** show the short message
choice. **Speech preview** uses the length of the entered text. A successful
short preview does not clear a live or long-message timeout. To confirm
recovery, try a fresh request in the affected category.

**Rule and manual voice failures.** If the ordinary voice works on the same
provider, two refusals of a selected voice within five minutes can temporarily
skip that voice. This includes ambiguous refusals such as HTTP 402 or 403.
A stalled rule can also get a delay for the affected input category. The
panel identifies the rule or manual override. A connection error, SDK
timeout, explicit quota error or authentication error does not count
against a rule or override.

A persistent or timed override stays saved. Repeated refusals raise an
override Repair. With **Require the selected voice**, Adaptive TTS keeps
trying that voice and never switches to normal speech or the backup.
Changing, clearing or expiring the override clears its failure history.
A next-request override is still used only once.

**Retrying and confirming recovery.** If a fallback fails, a delayed choice
remains a last resort. It does not shorten the working provider's first audio
deadline. After fixing the problem, click **Retry now** to clear the wrapper's
delays. This does not generate speech or clear a provider Repair. Automatic
retries also wait for new synthesis. Cached playback never confirms recovery.

The panel distinguishes **Using backup since** from **Last used backup**.
The original start time survives failed retries. When the retry delay expires,
the panel stops claiming that the backup is active until it takes over again.
The sensor reports `backup_since` during active failover, `last_backup_at`
for the latest backup success and `recovery_pending` when recovery still
needs confirmation. Use `retry_at` and `retry_labels` for retry times and
the corresponding provider, rule or override.

### Troubleshooting

Check **Last error** in the panel immediately after a failure. **Settings →
System → Repairs** reports a missing provider after three continuous minutes,
which allows for startup and short outages. Repeated primary outages raise
a warning even without a backup or rules. Check credentials, remaining
credit, network access and the first audio timeout. Empty audio, connection
failures, timeouts and ambiguous refusals alone do not mark a rule as broken.
Repeated rule rejections followed by successful ordinary speech can raise a
separate warning. A missing required override blocks speech until you restore
the voice, change or clear the override, or allow fallback.

Invalid rules and missing persistent voices are reported separately. Use the
rule number and name in **Configure** to find the affected rule, even when
two rules share a name. Integration diagnostics include routing counts,
selection, the last error and provider details. They omit spoken messages
and raw condition definitions.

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
cached speech for matching requests. When Home Assistant's file cache is
enabled, successful primary speech can survive restarts, including with a
matching rule, a persistent override or a configured backup. One-shot and
fallback audio stay specific to their request. Required manual voices use
a separate cache key so they never share a normal-volume fallback with
another request. A failed phrase leaves unrelated cached phrases intact.
Renaming or moving a rule, changing a backup voice or matching a lower
rule keeps the same primary cache entry when the effective provider,
language and speech options stay the same.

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
acceptance suites against Home Assistant's `dev` branch and the minimum
supported version. To test 2026.8.0 locally, use a separate environment,
install `requirements_real_ha_minimum.txt` in place of the first two pip
commands, then install the component requirements and run the suites above.

The browser harness covers delayed and failed responses, switching entities
and saving drafts. The live test uses Home Assistant's own frontend, native
conditions and authenticated WebSocket API. The speech tests use deterministic
providers, including an Assist turn that sets its own voice and a multi-player
announcement. Tests also exercise Home Assistant's Cloud, Wyoming and
ElevenLabs implementations with simulated transport failures and timeouts
while more reply text is arriving. Tests run the installed OpenAI implementation
(Speech or Realtime) with simulated SDK connection errors, timeouts, delayed
audio, requested voices and full reply recovery. They check MP3 passthrough
or the WAV stream before Home Assistant converts it. ElevenLabs tests include exhausted credit,
access errors and rate limits. The cache tests reload the integration and rebuild
Home Assistant's cache indexes from disk. For hardware verification,
try a normal and overridden sentence
on your providers, play an announcement to two speakers and confirm a local
backup takes over with the primary disconnected.

## License

Adaptive TTS is available under the [MIT License](LICENSE).
