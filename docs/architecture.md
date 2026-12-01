# Architecture: Baobao speaker + LAN cloud replica

State as of 2026-12-01. The protocol details behind each box are in [reverse-engineering/](reverse-engineering/README.md). Device access and the mutations made on the device are in [device-access.md](device-access.md). External GPU inference services on `rainpc` (`127.0.0.1:8200–8213`) and their SSH tunnel reachability are documented in [rainpc-services.md](rainpc-services.md).

## 1. Goal and principle

- The vendor cloud `*.ainirobot.com` is dead (the `jp-*` region is hard-wired at build time). The stock APK is kept unmodified on the device (design DD-13; the stock signer is not an AOSP key).
- A LAN **replica** server answers the vendor endpoints instead (`plans/cloud_server-replica/`). The device is redirected to it with a hosts file plus a system CA. New features plug in behind the replica's `AgentHook` and `SpeechBackend` interfaces.

## 2. Device side

| Item | Value | Source |
|---|---|---|
| Hardware / OS | RK3229, 4× ARMv7, ~490 MiB RAM, Android 5.1.1 userdebug, SELinux permissive | `docs/system-recon-and-dev-analysis.md` §1 |
| Speaker app | `com.cmcm.xiaobao.speaker.taiwan`, `/system/app/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk`, versionCode 10408, system app | `work/device/preflight-20261130T111912Z/summary.md` §1 |
| App uid | 10012 (`u0_a12`) | same, §7 |
| Processes | main, `:asr` (wake word, mic, Qnet/h2 ASR client), `:media` (`ORMediaService`: music + TTS playback), `:other` | same, §7; `AndroidManifest.xml:238` |
| Local listeners | tcp 127.0.0.1:54332, tcp6 :::9090, udp 0.0.0.0:54321 (uid 10012); adbd tcp 0.0.0.0:9876 | same, §7 |
| Name resolution | `/system/etc/hosts` maps 6 `jp-*` names to `192.168.50.10` (our change). Upstream DNS is public (168.95.1.1, 8.8.8.8, IPv6 RA DNS), so router-side DNS overrides would not work | `work/device/r1-step2/hosts.new`; preflight §5 |
| TLS trust | Our replica CA is installed as a **system** CA `/system/etc/security/cacerts/1bbc61a8.0`. API 22 has no network-security-config and no app pins a certificate | preflight §4; design DD-14 |
| Native libs on the path | `libqnet-arm.so` / `libclient.so` (Go HTTP/2 ASR client), `libKratosCodec.so` (Opus decode for TTS) | [h2asr.md](reverse-engineering/h2asr.md), [h2tts-kratos-opus.md](reverse-engineering/h2tts-kratos-opus.md) |
| Bundled prompts | 69 files in APK `res/raw` and 7 audio files in `assets/` (wav/mp3). Fixed prompts such as "network timeout" play locally; every dynamic reply needs `/text2audio` | jadx `resources/res/raw`, `resources/assets` |

## 3. Network path

```mermaid
flowchart LR
  subgraph Speaker["Speaker 192.168.50.64 (uid 10012)"]
    ASR[":asr<br/>libclient h2"]
    MAIN["main<br/>OkHttp"]
    MEDIA[":media<br/>TTS + player"]
    HOSTS["/system/etc/hosts<br/>jp-* → 192.168.50.10"]
  end
  subgraph Win["Windows host 192.168.50.10"]
    PP["netsh portproxy v4tov4<br/>:443 :80 :8888 :8003 → WSL:8120<br/>firewall: remote = speaker only"]
  end
  subgraph WSL["WSL (NAT IP changes on restart)"]
    MUX["mux.py 0.0.0.0:8120"]
  end
  ASR -- "TLS SNI jp-h2asr, ALPN h2" --> PP
  MAIN -- "TLS :443 / :8888" --> PP
  MEDIA -- "HTTP :8003 /text2audio<br/>HTTP :80 /ainirobot/*" --> PP
  PP --> MUX
```

- **Front door** (design DD-15): Windows `netsh interface portproxy` on 192.168.50.10 forwards device ports 443, 80, 8888 and 8003 to the replica in WSL on port 8120. `scripts/device/win-portproxy.ps1 -Action Show|Add|Remove` manages it; the user runs it in an elevated PowerShell. Re-run `-Action Add` after every WSL restart, because the WSL IP changes.
- **Single-port mux** (DD-16, `server/replica/mux.py`). Portproxy loses the original port, so routing uses only what the client sends:
  - First byte `0x16` (TLS ClientHello) → TLS with the replica leaf, whose SAN covers every replicated name. The SNI callback offers ALPN `h2` **only** to `jp-h2asr.ainirobot.com` (`mux.py:15,48-51`). ALPN h2 → `h2asr.serve_conn`, otherwise HTTP/1.1 (`mux.py:64-74`).
  - Any other first byte → plain HTTP/1.1.
  - HTTP/1.1 picks a role from the `Host` header (port stripped), and `/ainirobot/*` always goes to media (`mux.py:17-30`).
- Only port 8120 is allocated in `port_registry` (`server/replica/ports.json`). Ports 8121-8127 are emulator-only roles, used in the test range 18120-18127.

## 4. Replica modules and routes

| Module | Role | Routes | Notes |
|---|---|---|---|
| `server/replica/main.py` | entry point | `GET /ainirobot/<file>` (media, Range-aware) | `--mux-port 8120` for the real device; per-role listeners for the emulator |
| `server/replica/mux.py` | A1 front door (R1) | TLS/plain peek, SNI/ALPN, Host routing | DD-16 |
| `server/replica/front.py` | A1 HTTP/1.1 handler + route table + scrubbed JSONL log | `@route(role, method, regex)` | Logs keys and shapes only, never values of params, sign or tokens |
| `server/replica/stubs.py` | A2 stubs | passport `POST /oauth2/token`, `GET /ucenter/foundation/user`; speaker API (`checkBindMijia` → `is_bind:0`); OTA `GET /check/*` → `code:"404"` | Tokens are random per process; signs are never verified (DD-3) |
| `server/replica/nlu.py` | A3 NLU core | `POST /intent/invoke`; other jp-ovs paths ack with `code:"200"` | Builds the IntentProtocol from an AgentHook `Reply` (`build_intent_protocol`) |
| `server/replica/agent_hook.py` + `rules.json` | A3 AgentHook | — | `RuleTableHook` (regex rules, business table, `asr_default`) or `HttpHook` to an external agent with RuleTable fallback |
| `server/replica/h2asr.py` | A4 speech edge (ASR) | h2 `POST /streaming-asr` | Full-duplex h2, packet parse, Opus RMS gate, final result JSON |
| `server/replica/h2tts.py` | A4 speech edge (TTS) | `POST /text2audio`, `POST /text-asr/v1` | Multipart reply with a Kratos Opus blob |
| `server/replica/speech_backend.py` | `SpeechBackend` | — | `LocalSpeechBackend`: sherpa-onnx `vits-icefall-zh-aishell3` in a worker subprocess (`~/.local/opt/baobao-speech-venv`), resampled to 16 kHz, libopus-encoded. Falls back to a two-tone chime. `recognize()` returns a fixed text today |

Start command for the real device (from `server/replica/ports.json` `real_device.start`):

```
python3 server/replica/main.py --mux-port 8120 --bind 0.0.0.0 --media-host 192.168.50.10 \
  --tls-cert <replica leaf chain under work/recon/secret/> --tls-key <replica leaf key under work/recon/secret/>
```

## 5. Live voice loop (proven 2026-12-01)

```mermaid
sequenceDiagram
  participant U as User
  participant A as Speaker :asr
  participant R as Replica h2asr
  participant H as AgentHook (rules.json)
  participant M as Speaker main / :media
  participant T as Replica h2tts
  U->>A: wake word + speech
  A->>R: h2 POST /streaming-asr (DD**ASR**LIB packets, Opus 16 kHz)
  R-->>A: HEADERS :status 200 (immediately)
  A->>R: packets ... last idx < 0
  R->>H: utterance(source="asr", text=<canned>)
  H-->>R: Reply{command set_command value 5}
  R-->>A: DATA final JSON (asr_content.resource = IntentProtocol)
  A->>M: Directive general_command/set_command
  M->>M: BaseVolumeCommand: STREAM_MUSIC 3 → 5
  M->>T: POST :8003 /text2audio tex="音量调到五"
  T-->>M: multipart: json + Kratos Opus blob
  M->>U: AudioTrack 16 kHz speech
```

- Evidence: events `wo=R1-voice-fix-3` (ASR → volume works) and `wo=R1-tts-fix-1` ("Live TTS spoken reply audible; STREAM_MUSIC 3->5; zero 1009; decode cost 43ms") in `.specbase/events.sqlite`.
- The recognised text is **canned**. `LocalSpeechBackend.recognize()` returns a fixed string (`speech_backend.py:312-313`), and `rules.json` `asr_default` maps any non-silent ASR session to `set_command 5`. Silent sessions get an empty result (`h2asr.py:213-228`).

## 6. Test harness

| Tool | Purpose |
|---|---|
| `scripts/replica/check_vectors.py` | Runs test vectors TV-1..TV-12 (`plans/cloud_server-replica/test-vectors.json`) against a running replica and validates responses against `work/replica/schemas/`. `--no-spawn --mux-port 8120` targets the live mux. TV-12 replays a captured ptc 309 stream with no END_STREAM. Includes a numeric guard for bean fields such as `cpid` |
| `scripts/replica/leak_guard.py` | Scans tracked outputs for any of the literal secret values listed under `work/recon/secret/` and for sensitive query keys with real values. Must report 0 hits |
| `scripts/replica/run-m1.sh`, `m1_receipt.py`, `replica_mitm_addon.py` | Emulator acceptance (AVD API 22 armv7 + mitmproxy). M1-b: a mute-key long press plays a LAN mp3. M1-a: the push text query (`/text-asr/v1`) sets the volume. Both need **emulator-only** patches 0001-0003 (`patches/`, debug-signed, deploy FORBIDDEN). Receipts are under `work/replica/emu/` |
| `scripts/replica/make-ca.sh` | Creates the replica CA and leaf (output under `work/recon/secret/`) |
| `scripts/device/preflight.sh`, `r1-step1.sh`, `r1-step2.sh` | Device read-only preflight, hosts backup, hosts + CA install with rollback (see [device-access.md](device-access.md)) |

The emulator is a protocol and regression harness only. The deliverable is the real device (DD-13).

## 7. Current state vs planned

| Capability | State | Next step |
|---|---|---|
| Redirect (hosts + system CA + portproxy + mux) | **done**, live | Keep `win-portproxy.ps1 -Action Add` in sync after WSL restarts |
| h2asr transport and result | **done**, live | — |
| ASR recognition | **canned** (fixed text) | Real local ASR: decode the Opus uplink ([h2asr.md](reverse-engineering/h2asr.md) §4), run a Mandarin ASR model, and pass the text to the AgentHook |
| NLU | rule table (`rules.json`) | LLM or CMSAI agent behind `HttpHook` (plan `agent_voice-agent`, port 8126 reserved as a role). Free-form answers use `answer.type "T"` + `answer.text` ([nlu-intent-dispatch.md](reverse-engineering/nlu-intent-dispatch.md) §6) |
| TTS | **done**, local sherpa-onnx, live | Voice and quality tuning; multi-chunk replies untested |
| Device commands (volume) | **done**, live | Bluetooth and transport commands: same Directive path, untested live |
| Music / sound | emulator M1-b only | Live test of `answer.type "A"` with a LAN URL |
| Skills (weather etc.) | not started | Design DD-11: the replica queries a real weather API and answers `weather.get_weather` with `answer.type "T"`. API keys stay outside git |
| Passport / OTA / speaker API | stubs, live | — |
| Captive-portal Wi-Fi provisioning | deferred | Later plan; the SmartConfig flow is in [auth-and-registration.md](reverse-engineering/auth-and-registration.md) §2 |
