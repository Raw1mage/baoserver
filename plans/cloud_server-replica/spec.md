# Spec: cloud_server-replica

## Purpose

A LAN replica answers the six vendor-cloud dependencies the stock BAOBAO app still needs: jp-ovs `/intent/invoke`, jp-passport (incl. `:8888`), jp-xiaobaoapispeaker, jp-h2asr, jp-h2tts and OTA `/check/*`. It returns responses that the stock app executes locally, so voice commands can play music or sound, control volume and Bluetooth, and speak canned skills. Every wire shape comes from `work/replica/protocol-notes.md` and `work/replica/schemas/`. Development and acceptance happen in the emulator first. Nothing touches the real device or the router without a user gate.

## Requirements

### Requirement: Contract fidelity

The replica SHALL accept and emit only the shapes recorded in `work/replica/schemas/*.json`. A field marked unknown there SHALL NOT be invented; it is omitted or logged.

#### Scenario: Unknown request field

- **WHEN** a request carries a field that is absent from the schema
- **THEN** the replica logs the key name (never the value) and still answers with the schema-conformant response

### Requirement: Signs are accepted, not verified

The replica SHALL accept the S1, S2 and S3 `sign` values without verifying them (DD-3). It SHALL NOT store secret values in tracked files.

#### Scenario: Any sign value

- **WHEN** `/intent/invoke` arrives with any 32-hex `sign`
- **THEN** the response is the same as it would be with a correct sign

### Requirement: Executable NLU responses

`/intent/invoke` and the h2asr final result SHALL return an `IntentProtocol` with `code:"200"`, the echoed `sid`, and a `domain`/`intent`/`slots`/`answer` combination that maps to a local handler in protocol-notes §2.2.

#### Scenario: Play a LAN sound (M1-b)

- **WHEN** the emulator app sends `BizSpeaker.longTermPress` (mute-key long press)
- **THEN** the replica answers with `answer.type:"A"` and an `answer.audio` URL that points at a LAN-hosted file, and the `:media` process fetches and plays it

#### Scenario: Change volume (M1-a)

- **WHEN** an ASR session ends against the h2asr replica
- **THEN** the final result carries `asr_content.resource` = an IntentProtocol with `intent:"set_command"` and `slots.command_value[0].value:"30"`, and the emulator's `STREAM_MUSIC` volume changes

### Requirement: Benign stubs

Passport, the speaker API and OTA SHALL answer with the minimal accepting bodies (protocol-notes §1.5 and §7). OTA SHALL always answer "no update".

#### Scenario: OTA check

- **WHEN** the app calls `/check/updateApp`, `/check/updateRom` or `/check/updateWakeupModel`
- **THEN** the replica returns `{"code":"404","desc":"no update"}` and no download starts

### Requirement: Agent hook

The replica SHALL expose one internal interface, `AgentHook.handle(Utterance) -> Reply` (data-schema.json), which `agent/voice-agent` implements. The built-in implementation is a static rule table.

#### Scenario: No agent installed

- **WHEN** no external agent is configured
- **THEN** the static rule table answers and the replica still serves M1

### Requirement: Gated redirect

DNS overrides and the CA install happen only inside the emulator until the user approves the real-device gate (G-DEV) and the router gate (G-NET).

#### Scenario: Attempted device step without approval

- **WHEN** a task needs adb to the real device or a router change and no approval event exists
- **THEN** the task stops with `not-run` and raises a `[BRNS-ASK]`

## Acceptance Checks

- [ ] Every replica response in `test-vectors.json` validates against its schema in `work/replica/schemas/`.
- [ ] M1-b emulator receipt: a mitm flow shows a GET for the LAN audio file with status 200, and `:media` logcat shows playback start.
- [ ] M1-a emulator receipt: the `dumpsys audio` STREAM_MUSIC index changes to the requested value after the ASR session.
- [ ] The OTA, passport and bind stubs return the bodies in test vectors TV-5 to TV-8.
- [ ] Leak guard: 0 hits of the `work/recon/secret/leak-values*.txt` values in `server/`, `scripts/replica/`, `work/replica/` and this package.
- [ ] No real-device or router action happens without an approval event for G-DEV or G-NET.
