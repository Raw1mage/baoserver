# Design: baoserver

Citations: `path:line` without a prefix is relative to `work/apk/jadx/sources/`. Repo paths start with `server/`, `docs/` or `plans/`. Labels: **live**, **static**, **UNVERIFIED**, **UNKNOWN** (searched and not found).

## 1. Context

- Side A protocol surface is frozen in `docs/reverse-engineering/` (endpoint inventory, h2asr, NLU dispatch, h2tts Kratos Opus, pitfalls).
- `server/replica/` implements that surface and is proven live (`docs/architecture.md` §5). baoserver keeps every wire behaviour of it byte-compatible. Only what sits behind the wire changes.

## 2. Architecture

```mermaid
flowchart LR
  subgraph A[Side A: speaker 192.168.50.64]
    APP[xiaobao app :asr / :media]
  end
  subgraph EDGE[Edge: unchanged replica surface]
    MUX[mux :8120<br/>TLS SNI/ALPN + Host routing]
    H2ASR[h2asr adapter]
    H2TTS[h2tts adapter<br/>multi-chunk + Kratos Opus]
    NLU[/intent/invoke + stubs/]
  end
  subgraph CORE[baoserver core]
    CONV[Conversation manager<br/>session state, turn log]
    STT[(STT provider registry)]
    TTS[(TTS provider registry)]
    AG[(Agent adapter registry)]
    MAP[Reply mapper<br/>AgentReply -> IntentProtocol]
  end
  subgraph B[Side B]
    CMSAI[CMSAI daemon webhook 'bao'<br/>bound agent session]
    LLM[LLM API<br/>OpenAI-compat / Vertex + tools]
  end
  APP -- hosts + CA --> MUX
  MUX --> H2ASR & H2TTS & NLU
  H2ASR --> STT --> CONV --> AG
  AG --> CMSAI
  AG --> LLM
  AG --> MAP --> H2ASR
  H2TTS --> TTS
  STT -.-> VTX[Vertex Gemini via CMSAI] 
  STT -.-> SV[SenseVoice local]
  TTS -.-> VTX
  TTS -.-> SH[sherpa-onnx local]
```

One turn (sequence):

```mermaid
sequenceDiagram
  participant D as Speaker
  participant E as Edge (h2asr)
  participant S as STT provider
  participant G as Agent adapter
  participant T as h2tts + TTS provider
  D->>E: HEADERS (no END_STREAM), :status 200 sent at once
  D->>E: Opus packets idx 1..n, last idx<0
  Note over D: final_time_out timer starts (6 s default)
  E->>S: PCM 16 kHz (decoded from Kratos uplink)
  S-->>E: transcript
  E->>G: AgentRequest {device, session, transcript, context}
  G-->>E: AgentReply {speak_text, commands[], session}
  E->>D: asr_param + asr_content.resource = IntentProtocol(answer.type T)
  D->>T: POST /text2audio idx=1, tex=speak_text
  T-->>D: chunk 1 (idx=1) Kratos Opus
  D->>T: POST idx=2 (sn only)
  T-->>D: ... last chunk idx=-N
```

## 3. Module layout and migration from server/replica

Decision D-1: **package, not rename-in-place.** `server/replica/` stays as the frozen lab reference until phase P3 passes. baoserver is a new Python package `baoserver/` (repo root), seeded by copying the replica modules:

| baoserver module | Seeded from | Change |
|---|---|---|
| `baoserver/edge/mux.py` | `server/replica/mux.py` | none (config-driven SNI set) |
| `baoserver/edge/http1.py` | `front.py` | log path from config |
| `baoserver/edge/h2asr.py` | `h2asr.py` | `respond_packets` calls the STT registry and the conversation manager instead of `backend.recognize` + `nlu.HOOK` |
| `baoserver/edge/h2tts.py` | `h2tts.py` | multi-chunk state per `sn` (§8) |
| `baoserver/edge/stubs.py`, `nlu.py` | `stubs.py`, `nlu.py` | business table kept; user utterances go to the conversation manager |
| `baoserver/codec/kratos_opus.py` | `speech_backend.py:116-149` (encode), `h2asr.py:140-188` (decode) | extracted, plus a decode-to-PCM function |
| `baoserver/providers/{stt,tts}/*.py` | `speech_backend.py` (sherpa worker) | new registry, §6 |
| `baoserver/agent/*.py` | `agent_hook.py` | new contract, §5; `RuleTableHook` kept as provider `rules` |
| `baoserver/core/conversation.py`, `mapper.py` | `nlu.py:17-35` | new |
| `baoserver/ops/health.py` | — | new, §9 |

The emulator harness (`scripts/replica/check_vectors.py`, TV-1..TV-12) is pointed at baoserver unchanged. Passing it is the wire-compatibility gate of P0.

## 4. Latency budget and the speaker's timeouts

### 4.1 Client wait limits (static, jadx)

| Stage | Limit | Evidence | Effect when exceeded |
|---|---|---|---|
| h2asr connect (HEADERS → `:status 200`) | 15 000 ms | `com/cm/speech/http/StreamingQnet.java:40,453` | ASR error 1217 "Qnet Connect failed" (`com/cm/speech/asr/Er.java:69`). Seen **live** before the full-duplex fix (`docs/reverse-engineering/pitfalls.md`) |
| **h2asr final result after end of speech** | **6 000 ms default**, from pref `final_time_out` | `com/cm/speech/asr/g.java:10,12-14` | The timer starts when the client sends the negative (last) packet (`com/cm/speech/asr/d.java:1131-1136`, `this.f = currentTimeMillis`). It is checked by `k()` (`d.java:1220-1222`). Overtime runs `l()` (`d.java:1330-1336`), which emits `result.final.timeout` → `Er.EVENT_RESULT_FINAL_TIMEOUT` 10022 (`SpeechRecognitionService.java:637-640`, `orion/kratos/b/h.java:103-104`). The turn is lost |
| Adaptive growth | +2 000 ms per overtime, capped at 12 000 ms, persisted | `g.java:21-27` (called from `d.java:1333`) | Repeated timeouts widen the window to 12 s. Do **not** rely on this: it is persisted per device, and **UNVERIFIED** whether it ever shrinks back |
| Non-intent results | 4 000 ms | `d.java:46` (`j = 4000`), `d.java:1257` | Applies when the server has sent results **without** an intent. Do not send partials without an intent |
| h2tts connect | 3 500 ms default, overridable through the bundle key `com.orion.tts.connection.timeout` | `com/orion/a/a/a.java:11`, `com/orion/a/b/c.java:266-270` | Retry (`c.java:284`), then a TTS error. PN §9 recorded 5 000 ms at `c.java:277`; the two readings disagree, so **UNVERIFIED** which applies on the device |
| h2tts read (response body) | 10 000 ms per chunk request | `com/orion/a/b/c.java:271` | The chunk fails and the reply is silent |
| PCM starvation in the player | 10 s with an empty queue while not at EOF | `orion/kratos/media/c/a/b.java:186-194` (`h2tts-kratos-opus.md`) | Error 1011 |
| TTS text length | 6 144 GBK bytes | `com/orion/a/b.java:69-77` | Error 2005, nothing spoken |

### 4.2 Budget (cold device, 6 s window)

The whole of STT + agent + reply mapping must fit between the client's last packet and the final result:

| Step | Target | Notes |
|---|---|---|
| Opus decode + STT | ≤ 1.5 s | Streaming STT during upload, so most of the work is done before the last packet arrives. Vertex Gemini via CMSAI is a batch call: **measure in P1** |
| Agent | ≤ 3.5 s | Phase 1 webhook to a CMSAI session is the largest risk (§5.3) |
| Map + send | ≤ 0.1 s | |
| Margin | ≥ 0.9 s | |

TTS runs **after** the final result, inside its own 10 s per-chunk read window. A multi-chunk reply streams, so only the first chunk's latency is audible (§8).

### 4.3 Deadline policy (decision D-2)

- baoserver tracks `t_end` = the arrival of the negative-idx packet. At `t_end + agent_deadline_ms` (default 4 500), if the agent has not answered, baoserver sends the final result with a fixed hold line ("我想一下，等一下再問我一次") as `answer.type T`, and stores the late answer under the device id.
- The next wake whose transcript matches a "replay" pattern (for example 「剛剛呢」) speaks the stored answer.
- This is not a provider fallback. It is a deadline reply, and it is logged as `agent_deadline`.
- Risk: the hold line itself consumes the user's patience. The alternative of raising `final_time_out` on the device needs a pref write (G-DEV) and is left as an open question.

## 5. Agent contract (Side B)

### 5.1 Internal contract (JSON Schema)

```json
{
  "$id": "baoserver/agent-request.schema.json",
  "type": "object",
  "required": ["device", "session", "transcript", "context"],
  "properties": {
    "device": {"type": "object", "required": ["id"], "properties": {
      "id": {"type": "string", "description": "stable baoserver-assigned alias, never the hardware serial"},
      "model": {"type": "string"}, "volume": {"type": "integer", "minimum": 0, "maximum": 10},
      "locale": {"type": "string", "default": "zh-TW"}}},
    "session": {"type": "object", "required": ["id", "turn"], "properties": {
      "id": {"type": "string"}, "turn": {"type": "integer", "minimum": 1},
      "expires_at": {"type": "string", "format": "date-time"}}},
    "transcript": {"type": "object", "required": ["text"], "properties": {
      "text": {"type": "string"}, "stt_provider": {"type": "string"},
      "confidence": {"type": ["number", "null"]}, "audio_ms": {"type": "integer"}}},
    "context": {"type": "object", "properties": {
      "history": {"type": "array", "maxItems": 20, "items": {"type": "object",
        "required": ["role", "text"], "properties": {"role": {"enum": ["user", "agent"]}, "text": {"type": "string"}}}},
      "now": {"type": "string", "format": "date-time"},
      "capabilities": {"type": "array", "items": {"type": "string"}},
      "deadline_ms": {"type": "integer", "description": "time left before the speaker gives up (§4.3)"}}}
  }
}
```

```json
{
  "$id": "baoserver/agent-reply.schema.json",
  "type": "object",
  "required": ["speak_text", "commands", "session"],
  "properties": {
    "speak_text": {"type": "string", "maxLength": 1500, "description": "plain Mandarin; mapped to answer.type T"},
    "commands": {"type": "array", "items": {"$ref": "#/$defs/command"}},
    "session": {"enum": ["end_session", "continue"]},
    "audio_url": {"type": ["string", "null"], "description": "optional LAN media; mapped to answer.type A"}
  },
  "$defs": {"command": {"type": "object", "required": ["name"], "properties": {
    "name": {"enum": ["volume_set", "volume_up", "volume_down", "volume_max", "volume_min", "mute", "unmute",
                      "bt_open", "bt_close", "bt_connect", "play", "pause", "stop", "next", "previous"]},
    "value": {"type": ["integer", "null"], "minimum": 0, "maximum": 10}}}}
}
```

Command mapping (reply mapper → IntentProtocol, `docs/reverse-engineering/nlu-intent-dispatch.md` §4):

| `name` | `intent` (`orion/kratos/blades/command/ah.java:46-95`) | Slots |
|---|---|---|
| `volume_set` | `set_command` (`ah.java:66`) | `command_value[0].value` = string `"0".."10"` (values above 10 without `%` are refused, `BaseVolumeCommand.java:40-46`) |
| `volume_up` / `volume_down` / `volume_max` / `volume_min` / `mute` / `unmute` | `up_command` / `down_command` / `max_command` / `min_command` / `mute` / `unmute` | none |
| `bt_open` / `bt_close` / `bt_connect` | `open_command` / `close_command` / `connect_command` | none. The domain must **not** be `bluetooth` (`orion/kratos/blades/h.java:125-127`) |
| `play` `pause` `stop` `next` `previous` | same names | none |

Only **one** directive can ride a final result (`asr_content.resource` holds one IntentProtocol). When `commands` has a command **and** `speak_text`, the command intent is sent, and `answer.text` carries the speech. The command's own local confirmation string may be spoken as well (`BaseVolumeCommand.java:115-121`): **UNVERIFIED** which wins. When there is more than one command, only the first is executed and the rest are logged as `dropped_command` (risk R-6).

### 5.2 Phase 1 adapter: CMSAI webhook "bao"

What the LINE bot binding does (evidence: `skill("line-agent")`, `~/.local/bin/line-agent --help`, read 2026-12-01):
- `line-agent bind-session <group> <session-id> [--mode off|mention|active]` binds a LINE group 1:1 to one OpenCMS session worker.
- Inbound LINE messages are delivered into that session as A2A injections. Mode `off` disables the injection.
- The session answers asynchronously by calling `line-agent send <group> "<text>"`. The reply can be `held` until the group's next message, `reply` (free), or `push` (billed).
- The daemon endpoint is configurable per owner or per group (`line-agent endpoint [show|set|group]`). The CLI authenticates with `LINEBOT_API_URL` / `LINEBOT_API_TOKEN`.
- Only a dedicated `linebot:officer` session may be bound, never `★main` (skill rule 5).

What was **UNKNOWN** (`ragbase_query "line bot webhook agent binding"` and `"webhook bind session"` on the `linebotweb` store returned 0 hits):
- The gateway's internal ingress API (path, auth, payload) and whether it supports a synchronous reply.
- Whether CMSAI already has a generic hook type that a non-LINE source can register ("bao" does not exist yet).
- The turn latency of a bound session. It is an LLM agent turn with full context, so **expect seconds to tens of seconds**.

Design (decision D-3):
- The adapter is asynchronous with correlation. `POST <cmsai_hook_url>/bao` carries `AgentRequest` plus `turn_id`, with the bearer token from secrets. The bound session answers by calling back `POST <baoserver>/agent/reply` with `{turn_id, AgentReply}`. This mirrors `line-agent send`.
- baoserver waits until the deadline (§4.3). A late reply becomes the stored "late answer".
- The CMSAI-side work (the "bao" hook type, the `bao-agent` CLI or tool for the reply, the binding command) is a CMSAI change. It is out of this repo and is a dependency (open question Q-1).
- Risk R-1: the bound-session latency will usually exceed 3.5 s, so Phase 1 is expected to rely on the hold line plus replay. That is acceptable as a proof of the contract, but not as the final user experience. Phase 2 fixes the latency.

### 5.3 Phase 2 adapter: direct LLM API with tools

- The provider is OpenAI-compatible `/v1/chat/completions` or Vertex `generateContent`, selected in config. `stream=false` is the first cut. Budget: one LLM round plus at most one tool round.
- The system prompt states: spoken Mandarin, short (≤ 120 characters unless asked), no markdown.
- Tool schema (OpenAI `tools` form; Vertex uses the same JSON as `functionDeclarations`):

```json
[
  {"type": "function", "function": {"name": "set_volume", "description": "Set speaker volume 0-10",
    "parameters": {"type": "object", "required": ["level"], "properties": {"level": {"type": "integer", "minimum": 0, "maximum": 10}}}}},
  {"type": "function", "function": {"name": "adjust_volume", "description": "Volume one step up/down, or max/min/mute/unmute",
    "parameters": {"type": "object", "required": ["action"], "properties": {"action": {"enum": ["up", "down", "max", "min", "mute", "unmute"]}}}}},
  {"type": "function", "function": {"name": "bluetooth", "description": "Bluetooth: open (discoverable), close, connect",
    "parameters": {"type": "object", "required": ["action"], "properties": {"action": {"enum": ["open", "close", "connect"]}}}}},
  {"type": "function", "function": {"name": "playback", "description": "Media transport control",
    "parameters": {"type": "object", "required": ["action"], "properties": {"action": {"enum": ["play", "pause", "stop", "next", "previous"]}}}}},
  {"type": "function", "function": {"name": "get_weather", "description": "Weather for a place and day",
    "parameters": {"type": "object", "properties": {"place": {"type": "string"}, "day": {"type": "string"}}}}},
  {"type": "function", "function": {"name": "end_conversation", "description": "User is done; close the session", "parameters": {"type": "object", "properties": {}}}}
]
```

- Device tools are not executed by baoserver. They become `commands[]` and ride the final result (§5.1 mapping). `get_weather` is executed server-side, with the API key loaded from secrets.

## 6. STT / TTS provider contract

Decision D-4: providers are selected per role in config. **There is no automatic fallback.** When a provider fails, baoserver logs `provider_error{role, provider, code}`, the device gets the fixed error line 「語音服務暫時有問題」, and the turn ends.

```json
{
  "$id": "baoserver/provider.schema.json",
  "$defs": {
    "stt_request": {"type": "object", "required": ["pcm_s16le_16k", "locale"], "properties": {
      "pcm_s16le_16k": {"type": "string", "contentEncoding": "base64"}, "locale": {"type": "string"},
      "hints": {"type": "array", "items": {"type": "string"}}, "deadline_ms": {"type": "integer"}}},
    "stt_result": {"type": "object", "required": ["ok"], "properties": {
      "ok": {"type": "boolean"}, "text": {"type": "string"}, "confidence": {"type": ["number", "null"]},
      "latency_ms": {"type": "integer"}, "error": {"type": "string"}}},
    "tts_request": {"type": "object", "required": ["text"], "properties": {
      "text": {"type": "string"}, "voice": {"type": "string"}, "speed": {"type": "number"}}},
    "tts_result": {"type": "object", "required": ["ok"], "properties": {
      "ok": {"type": "boolean"}, "pcm_s16le_16k": {"type": "string", "contentEncoding": "base64"},
      "source_format": {"enum": ["pcm16k", "pcm24k", "mp3", "ogg_opus", "wav"]},
      "latency_ms": {"type": "integer"}, "error": {"type": "string"}}}
  }
}
```

| Provider id | Role | Engine | Notes |
|---|---|---|---|
| `vertex_gemini` | STT, TTS | Gemini on Vertex, reached through CMSAI (first test, user decision) | STT: an audio-in prompt that returns the transcript only. TTS: output is decoded to PCM, resampled to 16 kHz mono and encoded to Kratos Opus (`codec/kratos_opus.py`). The CMSAI endpoint and auth are **UNKNOWN** (Q-2) |
| `sensevoice_local` | STT | SenseVoice (sherpa-onnx runtime) in the LXC | CPU only. Latency measured in P1 |
| `sherpa_vits` | TTS | sherpa-onnx `vits-icefall-zh-aishell3` (today's engine, `server/replica/speech_backend.py:19-91`) | Proven live |
| `rules` | agent | `RuleTableHook` (`server/replica/agent_hook.py:12-37`) | Regression baseline only |

- The uplink audio is Kratos-framed 16 kHz Opus (`docs/reverse-engineering/h2asr.md`). `codec/kratos_opus.decode()` turns it into PCM before any STT provider. That decode is proven by the RMS gate in `server/replica/h2asr.py:140-188`.
- Every TTS provider returns PCM. Only the codec layer writes the Kratos container, which keeps the invariants in one place: 20 ms frames, `plen` ≤ 320 bytes, the `44 00 00 00` header (`h2tts-kratos-opus.md`).

## 7. What the speaker speaks for a free-form answer (decision D-5)

| Candidate | Dispatch path | Verdict |
|---|---|---|
| `domain=other`, `intent=play_res` | Registered in `orion/kratos/blades/h.java:31` to the conversation-session handler `orion/kratos/blades/e/b/a`. Its precheck `orion/kratos/blades/e/b.java:186-199` requires the Directive payload to be a `ConversationBean` with matching resource and type lists. A Directive from h2asr carries an `IntentProtocol` (`orion/kratos/blades/asr/orion/g.java:279-284`), so the precheck fails with "original data error". The internal sender of `play_res` is `orion/kratos/blades/e/a/b.java:12` | **Reject (static).** It is an internal app path, not a server path |
| `answer.type` contains `T`, with a domain/intent that has no provider and no command | Falls through to the generic fallback, which ends in `ContentHelper.hasTextPlay` → speak `answer.text` (`orion/kratos/blades/content/utils/ContentHelper.java:470-472`; chain in `docs/reverse-engineering/nlu-intent-dispatch.md` §5) | **Adopt.** Use `domain="chat"`, `intent="chat"` (neither is registered in `h.java` or `ah.java`). This is already the replica's `kind:"speak"` shape (`server/replica/nlu.py:30-31`). **UNVERIFIED live**: it is the first P1 acceptance item |
| Chat-like vendor domains (`chat`, `baike`, `joke`) | A grep for these literals under `orion/kratos` found no handler | No special handling exists. Same as the row above |
| `weather.get_weather` + `answer.type T` | `orion/kratos/blades/schedule/c/c.java:129-141` speaks `answer.text` | A fallback carrier if the generic path fails P1. Semantically wrong, so it is not the default |

The mapper always sets `answer.text` = `speak_text`, `answer.type` = `"T"` (or `"A"` + `audio` for media), and `text` = the transcript, so the history report is correct.

## 8. Long answers: multi-chunk h2tts (decision D-6)

Client behaviour (static):
- The first request carries `idx=1`, `sn`, and the full `tex` with all params. Every later request carries **only** `sn` and `idx` (`com/orion/a/b/a.java:38-62`: `tex` is added only when `i == 1`).
- The next idx is the lowest positive integer not yet in the received set (`com/orion/a/d/b.java:26-37`). A chunk with `idx <= 0` ends the stream (`d/b.java:48-53`). Otherwise the client requests the next chunk (`this.h.b(aVar.d)`).
- The player starts decoding only when the first chunk is `1` or `-1` (`orion/kratos/media/c/a/c.java:370`). Chunk N must be `idx = N`, and the last is `-N` (`h2tts-kratos-opus.md` row 7).

Server design:
- On `idx=1`, baoserver splits `tex` into sentences at `。！？；，` and newlines. It targets ≤ 60 characters per chunk (about 4-6 s of speech, < 320 kB Opus), synthesizes chunk 1 at once, and synthesizes the rest in the background. State is keyed by `sn`, with a TTL of 120 s.
- Every chunk is an independent Kratos container (`44 00 00 00` + frames), because each response is decoded separately (**UNVERIFIED**: whether the decoder state carries across chunks; P2 measures it).
- A one-chunk text returns `idx=-1`. N chunks return `1..N-1`, then `-N`.
- `tex_len` is logged per `sn`. The 6 144 GBK-byte client cap (§4.1) bounds a single answer. The agent contract caps `speak_text` at 1 500 characters (≈ 4.5 kB GBK).
- If a later chunk is not ready within 8 s (below the 10 s read timeout), baoserver returns a JSON `err_no` error (`com/orion/a/b/c.java:58-74`), logged as `tts_chunk_late`. The speaker stops mid-answer. There is no fallback provider.
- Risk R-4: multi-chunk replies have never been exercised live. The PCM starvation limit (10 s) also applies between chunks.

## 9. Multi-turn behaviour (decision D-7)

- **The device has no follow-up listening that the server can trigger.** The only re-listen site found is `InteractionSession.handleStartListen` (`orion/kratos/blades/f.java:110-114`), which is internal to the client. No IntentProtocol field that opens the mic after TTS was found. `single_round_end_flag` is parsed (`com/cm/speech/http/Result.java:103-104,309-310`), but no consumer that re-opens the mic was located. This is **UNVERIFIED**, and P3 tests `single_round_end_flag=0`.
- So each turn starts with a wake word. Multi-turn is server-side context only:
  - session key = `device.id`
  - the session continues while `AgentReply.session == "continue"` and the last turn is less than `session_idle_s` old (default 120 s)
  - history is capped at 20 turns (`context.history`)
  - `end_session`, the idle timeout, or the phrase 「結束」 closes the session
- `continue` is still useful: the agent can ask a question ("要設幾點？"), and the user's next wake answers it.
- Risk R-5: users expect a follow-up without a wake word. If P3 shows that `single_round_end_flag=0` keeps the mic open, D-7 is revised.

## 10. Deployment: LXC on asuspve (decision D-8)

- Host: a dedicated unprivileged LXC on asuspve (`192.168.50.87`), Debian 12, 2 vCPU, 2 GiB RAM (4 GiB if local SenseVoice or sherpa-onnx is enabled), static IP `<lxc_ip>` on the 192.168.50.0/24 LAN.
- **Storage: TBD.** It waits for wuyangadmin approval through `[BRNS-ASK]`. Per the asuspve red line, the rootfs and any model store go on `local-lvm` or `data-ssd`, never on PVE `/` (`AGENTS.md` §2.5). Model files (SenseVoice and vits-aishell3, about 1 GB) live on the data volume.
- There is no Docker. The service is a Python 3.12 venv under `/opt/baoserver`, run by systemd.
- The LXC binds 443, 80, 8888 and 8003 directly as root-dropped capabilities (`AmbientCapabilities=CAP_NET_BIND_SERVICE`) **or** keeps one port 8120 behind the Windows portproxy (see D-9). Both are served by the same mux.

## 11. Network cutover (decision D-9)

| Option | Device change | Path | Pros | Cons |
|---|---|---|---|---|
| **A. Re-point the Windows portproxy** to `<lxc_ip>:8120` | none | speaker → 192.168.50.10:{443,80,8888,8003} → LXC:8120 | Zero device writes. Revert = re-point to WSL. The proven path stays intact | Windows stays in the path: if it reboots or sleeps, the speaker loses its cloud. Two hops |
| B. Change the speaker's `/system/etc/hosts` to `<lxc_ip>` | su remount write (G-DEV) | speaker → LXC:{443,80,8888,8003} | No Windows dependency, one hop. The LXC binds the real ports | A `/system` write, a new mutation-ledger entry, and the same revert discipline as R1 step 2 (`docs/device-access.md` §3) |

**Recommendation: A first, then B.** Cut over with A in P4. It is reversible in seconds and needs no device approval. Once the LXC has passed 7 days of soak, do B in P5 under a G-DEV order, because a permanent fixture should not depend on a desktop PC. B reuses `scripts/device/r1-step2.sh` with a `hosts.new` that points at `<lxc_ip>`. The replica CA (`1bbc61a8.0`) stays valid, because the leaf SAN lists names, not IPs.

Revert:
- A: `win-portproxy.ps1 -Action Add` with the WSL target restores the old path.
- B: `ROLLBACK=1 scripts/device/r1-step2.sh`, or the next step-2 run writes `192.168.50.10` back.

## 12. Config layout

```
/etc/baoserver/
  baoserver.toml        # non-secret, git-tracked template in plans/baoserver/ then deploy/
  rules.json            # business table + canned replies (from server/replica/rules.json)
/etc/baoserver/secrets/ # 0700 root:baoserver, NOT in git
  gcp-sa.json           # Vertex service account (if not via CMSAI)
  cmsai-hook.token
  agent-callback.token
  weather.key
  tls/leaf-chain.pem, tls/leaf.key   # replica leaf; the CA key never leaves the build host
/var/lib/baoserver/     # sessions.sqlite, late-answer store, model cache link
/var/log/baoserver/     # baoserver.jsonl (scrubbed) + error.jsonl
```

`baoserver.toml` (shape):

```toml
[listen]   mux = "0.0.0.0:8120"        # P5: also 443/80/8888/8003
[device]   default_id = "bao-01"; locale = "zh-TW"
[stt]      provider = "vertex_cmsai"    # | sensevoice_local | canned
[tts]      provider = "vertex_cmsai"    # | sherpa_local | tone
[agent]    adapter = "cmsai_webhook"   # | llm_openai | llm_vertex | rules
           deadline_ms = 4500; session_idle_s = 120
[agent.cmsai_webhook] url = "<cmsai_hook_url>/bao"; token_file = "secrets/cmsai-hook.token"
[agent.llm_openai]    base_url = "<llm_base_url>"; model = "<model>"; key_file = "secrets/llm.key"
[log]      dir = "/var/log/baoserver"; scrub = true
```

Secrets are read only from the files named in `*_file` keys at start-up. The config never inlines a secret. `leak_guard.py` is extended to scan `deploy/` and `plans/baoserver/`.

## 13. Operations

- **systemd unit** `baoserver.service`: `Type=simple`, `User=baoserver`, `ExecStart=/opt/baoserver/venv/bin/python -m baoserver --config /etc/baoserver/baoserver.toml`, `Restart=on-failure`, `RestartSec=2`, `AmbientCapabilities=CAP_NET_BIND_SERVICE` (P5 only), `ProtectSystem=strict`, `ReadWritePaths=/var/lib/baoserver /var/log/baoserver`, `NoNewPrivileges=yes`, `LimitNOFILE=4096`. The sherpa or SenseVoice workers are child processes of the same unit.
- **Health**: `GET http://<lxc_ip>:8121/healthz`, on a separate admin port bound to the LAN only, returns `{status, uptime_s, build, providers:{stt,tts,agent: {name, last_ok_at, last_error}}, turns_24h, errors_24h}`. The checks are: mux listening, TLS leaf not expiring within 30 days, each selected provider's last probe at most 10 min old (a probe synthesizes 「測試」 and transcribes a stored 1 s clip). `/readyz` fails if any selected provider failed its last probe. The probe never switches provider.
- **Logs**: JSONL with the scrubbing rules of `server/replica/front.py:24-38` (keys and shapes only, no values of params, sign or tokens; transcripts are logged only if `log.transcripts=true`). `logrotate` runs daily, keeps 14 files, compresses with `copytruncate`. An error line is written for every provider or agent failure, with `kind`, `provider`, `turn_id` and an error class.
- **Metrics in the log**: per turn `t_end→stt`, `stt→agent`, `agent→final`, TTS first-chunk latency, `deadline_hit`.

## 14. Risks

| ID | Risk | Mitigation |
|---|---|---|
| R-1 | CMSAI bound-session latency exceeds the 6 s window | Deadline hold line + replay (D-2). Phase 2 direct LLM. Open question on raising `final_time_out` |
| R-2 | Vertex STT via CMSAI is batch-only, so the latency is too high | Measure in P1. SenseVoice local is selectable (by config, not by fallback) |
| R-3 | The generic `answer.type T` fallback is not proven live | P1 acceptance. The weather carrier is the reserve shape |
| R-4 | Multi-chunk h2tts never exercised. Decoder state across chunks unknown | P2 acceptance with 1-, 2- and 5-chunk texts |
| R-5 | No server-triggered follow-up listening | Context-only multi-turn. Test `single_round_end_flag=0` in P3 |
| R-6 | One directive per turn, so commands and speech conflict | The mapper sends the first command and logs the rest |
| R-7 | The Windows portproxy is a single point of failure | Cutover B in P5 |
| R-8 | No automatic fallback means a provider outage silences the speaker | `/readyz` alerting, plus a fixed local error line spoken from the tone backend ("服務暫時有問題") |
| R-9 | LXC storage not approved | P4 is blocked until wuyangadmin answers |
| R-10 | Vertex TTS sample rate is 24 kHz | Resampling to 16 kHz before the Opus encoder. Wrong rate = 1009 (`docs/reverse-engineering/pitfalls.md`) |
| R-11 | The TLS leaf expires | Health check warns 30 days ahead. Re-issue from the existing CA |

## 15. Decisions summary

D-1 package `baoserver/`, freeze `server/replica`; D-2 agent deadline 4.5 s with hold line and replay; D-3 CMSAI webhook asynchronous with callback; D-4 providers by config, no fallback; D-5 free-form answers as `answer.type T` on `domain=chat` / `intent=chat_reply`; D-6 sentence-split multi-chunk h2tts; D-7 server-side multi-turn context; D-8 Python venv + systemd in an LXC; D-9 cutover A then B.
