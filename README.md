# Adaptive TTS

Adaptive TTS gives Home Assistant a single speech entity that can choose a
voice at request time. For example, an Assist pipeline can use its usual voice
during the day, a softer English voice after bedtime, and the original German
voice for German replies. A local provider such as Piper can take over if the
primary provider fails.

The integration uses the text that Home Assistant supplies. It does not change
the conversation, translate the message, adjust volume or choose speakers.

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

Use **+ Add rule** and give each rule a short name. The list supports up to 50
rules per entity. The arrows change priority. Collapse rules to make ordering
easier. **Append rules** copies rules from another Adaptive TTS entity into
the current draft with new IDs. Review the copied voices before saving.

For an English bedtime rule, try these settings.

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

Top-level conditions use AND. Home Assistant's AND, OR and NOT groups work
inside a rule. Disabled rules and disabled conditions are skipped. Disabling
every condition can leave a rule with no restrictions, so turn off the whole
rule to stop it matching.

**Test conditions** checks the unsaved conditions and priority against current
Home Assistant state. It does not synthesize speech, check provider acceptance
or consume an override. **Save routing rules** validates changes and replaces
the live rules without reloading the speech entity for rule-only edits.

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

### Keep a voice until 07:00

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

`scope` accepts `next_request`, `persistent` (including timed overrides), or
`all` (the default). Clearing an override leaves saved rules intact.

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

## Provider failure and recovery

**Backup is optional.** Enabling it allows the backup provider to receive the
message text. Account requirements, usage limits and costs apply to each
provider, including retries and previews.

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

The **Speech preview** section can use a related Assist pipeline's settings
or compare Adaptive routing with either configured provider directly.
It shows the actual provider, language and options used. Preview audio uses
Home Assistant's temporary in-memory TTS stream and short-lived playback URL.
Generating through Adaptive TTS consumes a pending next-request override.
Previewing a provider directly bypasses the wrapper.

Adaptive TTS reports the provider's streaming capability to Assist. Providers
that need complete text can use Home Assistant's ordinary audio cache, including
long replies. The wrapper binds the voice policy when Home Assistant computes
the cache key for completed text, or when streamed synthesis starts. This lets
an action taken during the Assist turn affect the same reply if it happens
before synthesis. The private policy marker stays inside Home Assistant.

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
