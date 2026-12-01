# Design: cloud_server-replica

## Context

- The vendor `jp-*.ainirobot.com` cluster is dead. The CN backend is unusable for the stock client (recon DD-10). The region is fixed at build time (recon DD-9). The stock signer is not an AOSP key (firmware DD-4 input), so the stock APK keeps running and the cloud is replaced around it.
- Protocol facts come from static recovery only: `work/replica/protocol-notes.md` (handshake, intent dispatch, per-endpoint shapes) and `work/replica/schemas/*.json`. No ASR, NLU or TTS response has ever been observed live.
- Harness: emulator AVD on DD-1 option B (firmware plan), build `emu0002` (0001+0002 patches), mitmproxy user-space with the user CA installed (`scripts/recon/emu-mitm.sh`).
- Key dispatch fact (protocol-notes §2.1, §2.5):
  - A plain `/intent/invoke` reply is consumed by its caller and is never dispatched to commands. Commands (volume, Bluetooth) run only for IntentProtocols that arrive as the h2asr final result, a push text query, or a schedule fan-out.
  - The mute-key long press (`BizSpeaker.longTermPress`) hands its `/intent/invoke` reply straight to the content player. That gives a mic-free path for play-sound.

## Goals / Non-Goals

**Goals**

- Answer the six dependencies with schema-faithful responses: jp-ovs `/intent/invoke`, jp-passport `:8888`, jp-xiaobaoapispeaker, jp-h2asr, jp-h2tts, OTA `/check/*`.
- M1 in the emulator: (a) a volume intent that the app executes; (b) a play-sound intent with a LAN audio URL that `:media` plays.
- Define the `AgentHook` interface handed to `agent/voice-agent`.
- Keep a one-step revert: remove the DNS overrides and the replica disappears.

**Non-Goals**

- Agent logic, LLM, real ASR, NLU or TTS engines. They plug in behind `AgentHook` and `SpeechBackend` in later milestones or in `agent/voice-agent`.
- Qnet legacy ASR, TXDevice, Mi push, Mi IoT, telemetry and other drop/bypass rows of `docs/cloud-dependency-map.md` §4.
- Verifying client signs, or any vendor-secret-dependent service.
- Captive-portal provisioning.

## Architecture

IDEF0 (`idef0.json`) is the skeleton and the code map:

- A1 Front Door & Routing: TLS termination with our CA, host/port → handler routing, request logging with scrubbing.
- A2 Session & Stubs: passport `:8888`, speaker API (bind, wifi info), OTA no-update.
- A3 NLU Core: `/intent/invoke` handler. It runs business intents (BizSpeaker, BizUser, reports) through a table and user utterances through `AgentHook`. Builds IntentProtocol.
- A4 Speech Edge: the h2asr stream (framing decode, final result carrying the IntentProtocol) and h2tts (multipart audio) on top of a `SpeechBackend` interface.
- A5 Emulator Acceptance: drives the AVD through `emu-mitm.sh`, collects receipts, runs gates.

GRAFCET (`grafcet.json`):
- A1+A2 → A3 (M1-b) → A4 (M1-a) → A5.
- A5 failure returns to the owning activity through the blocker hub.
- The real-device and router gates (G-DEV, G-NET) sit after A5. They are user approvals, never automatic.

## Decisions

- DD-1: **Stack: Python 3.12, standard library first; `h2` only for the h2asr listener.**
  - Why: the repo's tooling is bash plus Python 3.12 (`scripts/recon/*.py`). The existing user-space venv `$HOME/.local/opt/mitmproxy-venv` already carries `mitmproxy` 12.3.1, `h2` 4.4.1 and `flask` 3.1.3.
  - One venv serves both the harness and the replica, so the install is zero new.
  - The endpoints are tiny JSON or form handlers; `http.server` + `ssl` covers HTTP/1.1. h2asr needs HTTP/2 framing, which `h2` provides.
  - Rejected: Node/Bun, not present for services here and a second runtime; Go, new toolchain; Flask for everything, no HTTP/2.
- DD-2: **Redirect = dns+ca.**
  - Emulator: mitmproxy maps `jp-*.ainirobot.com:{443,8888,8003,80}` to the replica's local ports (hosts-file semantics, Host and SNI unchanged), and our CA lives in the AVD user store.
  - Real device: LAN DNS overrides plus our CA in the device user store. Both are user gates: G-DEV for the CA on the device, G-NET for router DNS.
  - Because ports < 1024 are not bindable here, the real-device front door needs a port-forward on the replica host. Decided at G-NET.
- DD-3: **Signs are accepted, never verified** (protocol-notes §1.4).
  - S1 `/intent/invoke`, S2 passport, S3 speaker API are logged as present or absent only.
  - The replica holds no vendor secret.
- DD-4: **Port range 8120–8127** from the project range 8100–8999 (registry list 2026-11-30: 8100–8111 taken, 8120–8127 free). Allocate through `port_registry` at task 2.1. Do not bind before then.
  - 8120 front (TLS 443 equivalents)
  - 8121 passport :8888
  - 8122 h2tts :8003
  - 8123 OTA :80
  - 8124 h2asr (h2)
  - 8125 LAN media file host
  - 8126–8127 spare
- DD-5: **M1 ordering: play-sound (M1-b) first, then volume (M1-a).**
  - M1-b needs only `/intent/invoke` plus a file host, through the mute-key long-press path.
  - M1-a needs the h2asr replica, because commands only run from Directives (protocol-notes §2.5).
  - The fixed-speech reply via `firstConnect`, which needs h2tts, is the fallback proof if TTS turns out simpler.
- DD-6: **LAN audio URLs carry the path segment `ainirobot`** (`http://<lan>:8125/ainirobot/<file>.mp3`). AnswerBean then classes them as Orion type 18 (`AnswerBean.java:183-210`). Whether type 0 plays is unknown, so this avoids the unknown. Verified at M1-b.
- DD-7: **Weather and canned skills are a later milestone (M3).** The replica serves `weather.get_weather` with `answer.type:"T"` and the text; the app speaks it via h2tts. There is no card rendering (headless device).
- DD-8: **AgentHook contract** (data-schema `Utterance`, `Reply`): `handle(Utterance) -> Reply`.
  - The replica maps a `Reply` to an IntentProtocol. `agent/voice-agent` implements the hook out of process over HTTP on 8126.
  - The built-in implementation is a static rule table.
- **DD-11**: User rulings 2026-11-30. First, if no unpatched emulator trigger exists for the mute-key long press or the ASR session start, an emulator-only patch is allowed under the same terms as firmware DD-11: debug-signed, emu_only, deploy FORBIDDEN, and not counted for firmware 2.5 or G3. Second, if the libqnet h2asr wire protocol cannot be decoded, M1-a uses the push text-query path (xb.asr:8003 /text-asr/v1) and real ASR moves to M2. Third, M1 passes on the action alone (STREAM_MUSIC changes; :media plays the LAN file), and spoken replies through h2tts move to M2. Fourth, M3 weather uses a real weather API queried by the replica: outbound internet from the replica host is allowed, and any API key lives in work/recon/secret/ or an env file outside git.
- **DD-12**: M1 acceptance and rulings, 2026-11-30. Officer: the M1 artifacts are accepted after a re-hash of 25 files. Patch 0003 forcing the MuteKeyProcessor TYPE_WIFI gate counts as an emulator trigger under DD-11, because the AVD has no Wi-Fi. The TV-2 change from 30 to 3 is accepted, because BaseVolumeCommand.java:40-46 caps a value without % at 10. User: task 1.3 (Qnet probe) is deferred to M2 (4.1), where the AVD harness gets mic input, either host audio or injected PCM, to capture the libqnet wire protocol. User: the M1-b reliability defect is to be fixed now by revising patch 0002, so that media-callback registration is queued until OrionMediaClient field d exists instead of being dropped. Acceptance is 3/3 consecutive M1-b runs reaching OrionMediaPlayer state=2.
- **DD-13**: User corrected the goal on 2026-11-30. The deliverable is a replacement server that the REAL 小豹 device connects to. It must carry the old cloud features (NLU, ASR, TTS, music/sound, device-control intents, weather) and allow new features. Reproducing device functions in the emulator is not a goal. The emulator stays a protocol and regression harness only. The M2 emulator-mic work and the emulator Qnet probe are cancelled. Task 1.3 will capture the h2asr wire protocol from the real device's own mic once its jp-h2asr traffic reaches our listener. The milestones are re-scoped to the real device: (R0) a read-only device preflight covering the CA-trust route, root availability and the redirect path; (R1) route the device's jp-* traffic to the replica under G-DEV/G-NET; (R2) the real device plays a LAN sound and changes volume from the replica; (R3) real ASR/TTS from the device mic; (R4) new features through AgentHook.
- **DD-14**: Use R1 route A with root through the device's own /system/xbin/su, because the user ruled it on 2026-11-30 (gates G1 + su write), and su gives uid 0 without a prompt and without restarting adbd (R0-live preflight 20261130T111912Z). The route edits /system/etc/hosts and adds one system CA on the device, so it does not depend on router DNS. That matters because the device uses public resolvers and gets its DNS over IPv6 RA. /system is ext4 with no dm-verity, and a power-cycle restores ADB (proven 2026-11-30). adb root stays FORBIDDEN, so gate G2 is unused. The work runs as two separately ordered steps: step 1 records the pre-state, backs up the hosts file to /data/local/baobao-failover/orig, and tests remount rw then ro immediately, with no write to /system; step 2 (the hosts + CA write) waits for its own work order.
- **DD-15**: Use the Windows host 192.168.50.10 as the replica front door for the real device, because the user ruled it on 2026-11-30 (wo=R1-step2-prep): Windows `netsh interface portproxy v4tov4` listens on 192.168.50.10 and forwards to the replica running in WSL (NAT, eth0 currently 192.168.52.170, which changes on WSL restart, so the forwarding script resolves it at run time). An inbound firewall rule scoped to remote 192.168.50.64 admits only the speaker. The device hosts file maps every replicated jp-* name to 192.168.50.10. Windows admin changes (portproxy, firewall) are run by the user, not by an agent.
- **DD-16**: Serve the real device through ONE replica port, 8120 (the only port_registry allocation), because portproxy maps every device-side port (443, 80, 8888, 8003) to the same WSL port and the original port is lost: server/replica/mux.py peeks the first byte (0x16 = TLS ClientHello -> TLS with the replica leaf whose SAN lists every replicated name, ALPN h2 -> h2asr, else HTTP/1.1; anything else = plain HTTP/1.1), then routes HTTP/1.1 by Host header and path (/ainirobot/* = LAN media). The per-role ports 8121-8127 stay emulator-only (test range 18120-18127); no extra registry entries are needed for R1. Verified 2026-11-30: TV-1..TV-9 9/9 and SNI handshakes for all 7 names validate against the dedicated replica CA on 8120.

## Risks / Trade-offs

- h2asr wire protocol lives in native `libqnet-arm.so`; Java shows only payload framing — mitigation: task 1.3 captures the first Qnet session against a raw h2 listener in the emulator before 2.5 is built; if undecodable, M1-a falls back to the push text-query path (`text-asr/v1`, plain HTTP JSON) or a firmware-plan patch.
- ASR audio codec unknown (640 B per 160 ms, compressed natively) — mitigation: M1-a needs no recognition; the stub ignores audio and returns a fixed result. Real ASR waits for codec recovery.
- Mic-free triggers (mute-key long press, ASR start) not traced to an emulator input — mitigation: task 1.4 resolves the key source; fallback `input keyevent` or a test-only broadcast documented in the receipt.
- LAN audio URL classing (audio_type 0) unknown — mitigation: DD-6 path segment.
- Static-only evidence for every response shape — mitigation: each M1 step records a mitm flow + logcat receipt; any mismatch updates `work/replica/schemas/` first, then code.
- Real-device CA install and router DNS are irreversible-looking user actions — mitigation: gates G-DEV / G-NET, revert = remove DNS overrides.

## Critical Files

- `work/replica/protocol-notes.md` — the protocol SSOT (handshake, dispatch, per-endpoint shapes, unknowns).
- `work/replica/schemas/*.json` — wire contracts; tests validate against them.
- `server/replica/` — the replica tree (modules listed in `idef0.json`).
- `scripts/replica/run-m1.sh` — emulator acceptance driver for M1.
- `scripts/recon/emu-mitm.sh` — existing emulator + mitm harness reused for redirect.
- `docs/cloud-dependency-map.md` — scope source (replicate / stub / drop / bypass column).
