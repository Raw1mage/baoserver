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
    MUX[mux :443 :80 :8888 :8003 (+:8120)<br/>TLS SNI/ALPN + Host routing]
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
    CMSAI[CMSAI cmsgw gateway: plugin hook 'bao'<br/>bound agent session]
    LLM[Vertex Gemini + tools via cmsgw Mode A<br/>OpenAI-compat secondary]
  end
  APP -- hosts + CA --> MUX
  MUX --> H2ASR & H2TTS & NLU
  H2ASR --> STT --> CONV --> AG
  AG --> CMSAI
  AG --> LLM
  AG --> MAP --> H2ASR
  H2TTS --> TTS
  STT -.-> VTX[Vertex Gemini<br/>cmsgw Mode A relay]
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
  Note over D: final_time_out timer starts (6 s stock, 12 s after D-10)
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
| `baoserver/ops/health.py` | — | new, §13 |

The emulator harness (`scripts/replica/check_vectors.py`, TV-1..TV-12) is pointed at baoserver unchanged. Passing it is the wire-compatibility gate of P0.

## 4. Latency budget and the speaker's timeouts

### 4.1 Client wait limits (static, jadx)

| Stage | Limit | Evidence | Effect when exceeded |
|---|---|---|---|
| h2asr connect (HEADERS → `:status 200`) | 15 000 ms | `com/cm/speech/http/StreamingQnet.java:40,453` | ASR error 1217 "Qnet Connect failed" (`com/cm/speech/asr/Er.java:69`). Seen **live** before the full-duplex fix (`docs/reverse-engineering/pitfalls.md`) |
| **h2asr final result after end of speech** | **6 000 ms default**, from int pref `final_time_out` in SharedPreferences file `asr_prefer` (`com/cm/speech/a/a.java:12,27-29`), read once when the `:asr` service starts (`com/cm/speech/asr/SpeechRecognitionService.java:101` → `g.a()`; service runs in process `:asr`, manifest `AndroidManifest.xml:322-325`) | `com/cm/speech/asr/g.java:10,12-14` | The timer starts when the client sends the negative (last) packet (`com/cm/speech/asr/d.java:1131-1136`, `this.f = currentTimeMillis`). It is checked by `k()` (`d.java:1220-1222`). Overtime runs `l()` (`d.java:1330-1336`), which emits `result.final.timeout` → `Er.EVENT_RESULT_FINAL_TIMEOUT` 10022 (`SpeechRecognitionService.java:637-640`, `orion/kratos/b/h.java:103-104`). The turn is lost |
| Adaptive growth | +2 000 ms per overtime, capped at 12 000 ms, persisted | `g.java:21-27` (called from `d.java:1333`) | Repeated timeouts widen the window to 12 s. Do **not** rely on this: it is persisted per device, and **UNVERIFIED** whether it ever shrinks back |
| Non-intent results | 4 000 ms | `d.java:46` (`j = 4000`), `d.java:1257` | Applies when the server has sent results **without** an intent. Do not send partials without an intent |
| h2tts connect | 3 500 ms default, overridable through the bundle key `com.orion.tts.connection.timeout` | `com/orion/a/a/a.java:11`, `com/orion/a/b/c.java:266-270` | Retry (`c.java:284`), then a TTS error. PN §9 recorded 5 000 ms at `c.java:277`; the two readings disagree, so **UNVERIFIED** which applies on the device |
| h2tts read (response body) | 10 000 ms per chunk request | `com/orion/a/b/c.java:271` | The chunk fails and the reply is silent |
| PCM starvation in the player | 10 s with an empty queue while not at EOF | `orion/kratos/media/c/a/b.java:186-194` (`h2tts-kratos-opus.md`) | Error 1011 |
| TTS text length | 6 144 GBK bytes | `com/orion/a/b.java:69-77` | Error 2005, nothing spoken |

### 4.2 Budget (window W = `final_time_out`)

The whole of STT + agent + reply mapping must fit between the client's last packet and the final result. W is 6 000 ms on a stock device and 12 000 ms after the D-10 pref write (§4.4):

| Step | Target (W = 12 s) | Target (W = 6 s, stock) | Notes |
|---|---|---|---|
| Opus decode + STT | ≤ 1.5 s | ≤ 1.5 s | Vertex Gemini STT is a batch call: **measure in P1** |
| Agent | ≤ 9.0 s | ≤ 3.5 s | Derived by §4.3 |
| Map + send | ≤ 0.1 s | ≤ 0.1 s | |
| Network/clock margin | ≥ 1.4 s | ≥ 0.9 s | |

TTS runs **after** the final result, inside its own 10 s per-chunk read window. A multi-chunk reply streams, so only the first chunk's latency is audible (§8).

### 4.3 Deadline policy (decision D-2, re-derived for D-10)

User decision 2026-12-01 (Q-6/Q-2): do **both** — widen the window on the device (D-10) **and** keep the hold line plus replay.

- Config `device.final_time_out_ms` states the window the device is known to use (12 000 after D-10, 6 000 if the pref write is not done or is reverted). baoserver never guesses it.
- baoserver tracks `t_end` = arrival of the negative-idx packet. The final-result deadline is `t_final = t_end + final_time_out_ms − send_margin_ms` (default margin 1 500 ms, covers the Wi-Fi RTT and the device clock check in `d.java:1220-1222`).
- The agent deadline is computed per turn: `agent_deadline = t_final − now_after_stt − map_ms(100)`. With W = 12 000 and STT at 1.5 s this gives **≈ 9.0 s**. With W = 6 000 it gives ≈ 3.0-3.5 s. `context.deadline_ms` in the AgentRequest carries the value to the agent.
- The agent is **never assumed to answer synchronously** (CMSAI officer, 2026-12-01). Every adapter runs through the asynchronous turn lifecycle of §5.4. If the reply has not arrived by `agent_deadline`, baoserver sends the final result with the fixed filler line 「稍等，我想一下。等一下問我『剛剛呢』。」 as `answer.type T`. The turn stays `pending`, and the late reply is kept under the device id (TTL 10 min).
- Delivery of a late answer: the next wake within the TTL whose transcript matches a replay pattern (「剛剛呢」, 「答案呢」) speaks the stored answer. There is no push path to the speaker: the vendor push channels are dead (`docs/reverse-engineering/endpoint-inventory.md` §2), so a late answer can only ride the next wake.
- This is not a provider fallback. It is a deadline reply, logged as `agent_deadline`.
- Never exceed W: a result after W is dropped by the client and the persisted window grows (`g.java:21-27`), which only matters if W < 12 000.
- Risk R-12: with W = 12 s the user hears up to ~10.5 s of silence before the hold line. There is only one final result per turn, so no earlier filler is possible on this path (**UNVERIFIED** whether a partial `status` 1-2 result with no intent plays anything; it would trigger the 4 s non-intent rule, so it is not used).

### 4.4 Widening the window on the device (decision D-10, G-DEV)

Facts (static):
- Pref file: `/data/data/com.cmcm.xiaobao.speaker.taiwan/shared_prefs/asr_prefer.xml`. The SharedPreferences name is `asr_prefer` and the mode is private (`com/cm/speech/a/a.java:12`). The package name comes from `AndroidManifest.xml:5`. The file is owned by uid 10012 (`u0_a12`).
- Key: `final_time_out`, stored as `<int name="final_time_out" value="..."/>`. It is read by `getInt(key, 6000)` (`a.java:27-29`, `g.java:12-14`) and written with `commit()` (`a.java:31-35`).
- It is read once, in `SpeechRecognitionService.onCreate` (`SpeechRecognitionService.java:101`), in process `:asr` (`AndroidManifest.xml:322-325`). A running `:asr` keeps the old value in memory.
- The client itself writes the key in `g.c()` on every overtime (`g.java:21-27`), and only while the value is below 12 000. The file can therefore be absent (never timed out) or already hold 8 000 / 10 000 / 12 000.
- Log marker after a reload: `FinalTimeOut: init final time out value:<n>` (`g.java:13`).

Proposed value: **12 000 ms.** This is the client's own cap. At this value `g.c()` never rewrites the key, so the setting is stable and cannot be overwritten by the app.

Procedure `scripts/device/asr-pref.sh` (new; it follows the `r1-step2.sh` discipline: fail closed, pinned artifacts, read-only preflight, trap rollback, temp cleanup):
1. **Preflight (read-only).** Check adb `device`, `su 0 id` = uid 0, the health baseline (4 uid-10012 processes, wlan0, listeners as in `docs/device-access.md` §4), and record the `:asr` pid. Read whether the pref file exists, plus its md5, `ls -lZ` (owner, mode, context) and contents; raw output goes to `work/recon/secret/device/<run>/`.
2. **Backup.** `su 0 cp -p <pref> /data/local/baobao-failover/orig/asr_prefer.xml` and verify the md5 read-back. If the file is absent, write the marker `asr_prefer.absent` instead.
3. **Build on the host.** Pull a copy through `su 0 cp` → `/data/local/tmp/baobao-pref/` → `adb pull`. Set or replace only the `final_time_out` int (or create a minimal `<map>` with that one key), then push the new file back to the staging dir and pin it with md5. The device has no `sed` (`docs/device-access.md` §2.5), so all editing happens on the host.
4. **Write.** `su 0 kill <:asr pid>`. Immediately after, `su 0 cp` the staged file over the pref, then `chown` it to `u0_a12:u0_a12`, `chmod 660`, and `chcon` it to the context recorded in step 1. The kill comes first so that a live `:asr` cannot `commit()` its old map over the new file.
5. **Reload and verify.** Wait for `:asr` to come back (a service restart by the system is **UNVERIFIED**). If it is not back within 30 s, `su 0 am startservice` is **not** used; the device is power-cycled instead, which is the proven recovery (`docs/device-access.md` §2.7). Pass criteria: logcat shows `init final time out value:12000`, the pref md5 equals the staged md5, and the health baseline is unchanged.
6. **Rollback** (trap on any failure after step 4, or `ROLLBACK=1`): kill `:asr`, then restore the backup (or delete the file if the marker says it was absent). Set the attributes and verify the md5. Reload `:asr` the same way.

Ledger: this is a new `docs/device-access.md` §3 entry, with its revert as above. If the user later resets the app data, the pref returns to 6 000. baoserver's config `device.final_time_out_ms` must then be set back to 6 000 (§4.3); nothing detects this automatically. Risk R-13.

## 5. Agent contract (Side B)

### 5.1 Internal contract (JSON Schema)

```json
{
  "$id": "baoserver/agent-request.schema.json",
  "type": "object",
  "required": ["turn_id", "device", "session", "transcript", "context"],
  "properties": {
    "turn_id": {"type": "string", "description": "unique per turn (UUID); REQUIRED; correlates the async reply"},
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

**The turn contract is FROZEN (2026-12-01).** Inbound: `{turn_id, device, session, transcript, context}` (`turn_id` required). Reply: `{speak_text, commands[], session}`. Every adapter (`llm_direct`, `cmsai_hook`, `rules`, `echo`) consumes and produces exactly these two documents, so the CMSAI hook adapter is a thin transport swap. A change to either schema needs a new decision entry. On the wire, the reply is wrapped as `{turn_id, reply}` (§5.4).

Command mapping (reply mapper → IntentProtocol, `docs/reverse-engineering/nlu-intent-dispatch.md` §4):

| `name` | `intent` (`orion/kratos/blades/command/ah.java:46-95`) | Slots |
|---|---|---|
| `volume_set` | `set_command` (`ah.java:66`) | `command_value[0].value` = string `"0".."10"` (values above 10 without `%` are refused, `BaseVolumeCommand.java:40-46`) |
| `volume_up` / `volume_down` / `volume_max` / `volume_min` / `mute` / `unmute` | `up_command` / `down_command` / `max_command` / `min_command` / `mute` / `unmute` | none |
| `bt_open` / `bt_close` / `bt_connect` | `open_command` / `close_command` / `connect_command` | none. The domain must **not** be `bluetooth` (`orion/kratos/blades/h.java:125-127`) |
| `play` `pause` `stop` `next` `previous` | same names | none |

Only **one** directive can ride a final result (`asr_content.resource` holds one IntentProtocol). When `commands` has a command **and** `speak_text`, the command intent is sent, and `answer.text` carries the speech. The command's own local confirmation string may be spoken as well (`BaseVolumeCommand.java:115-121`): **UNVERIFIED** which wins. When there is more than one command, only the first is executed and the rest are logged as `dropped_command` (risk R-6).

### 5.2 Adapter `cmsai_hook`: generic CMSAI plugin-hook binding, plugin id "bao"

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

Design (decision D-3, amended 2026-12-01 per user Q-1):
- **The CMSAI side is a STANDARD generic "plugin hook ↔ agent session" binding in the daemon, not a bao-only hack.** Future plugins reuse it, and "bao" is only the first plugin id. The opencode duty officer owns it (assignment pending, external delivery). baoserver targets that generic contract and adds nothing bao-specific to the daemon.
- Expected generic contract (baoserver's requirement; the final shape belongs to the owner, and everything below is **UNKNOWN until delivered**):
  - **Register / bind.** A plugin id (`bao`) is bound 1:1 to an agent session, the same way `line-agent bind-session` binds a group, with a mode (`off`/`active`).
  - **Ingress.** `POST <daemon>/hooks/<plugin_id>/events` with a bearer token per plugin. The body is an opaque plugin payload (here: `AgentRequest` + `turn_id` + `reply_to`) delivered into the bound session as an A2A injection.
  - **Egress.** The bound session answers through a generic tool or CLI (the analogue of `line-agent send`), which POSTs `{turn_id, payload}` to the plugin's registered `reply_to` URL (here: `POST <baoserver>/agent/reply` with `AgentReply`, plus a bearer token).
  - **Optional synchronous mode.** If the daemon offers `?wait=<ms>`, the adapter uses it and skips the callback. Otherwise it relies on the callback.
- The adapter is asynchronous with correlation by `turn_id`, and its deadline comes from §4.3. A late reply becomes the stored "late answer".
- Owner and status (CMSAI officer reply 2026-12-01, aligned 2026-12-02 via `Q2-gemini-cli-vertex-relay`, Wave 1A live via `wo=Q2-wave1a-live-baobao`): the generic hook belongs to the CMSAI side under the unified **`cmsgw` External App Gateway** (`plans/gateway_external-agent-binding/` in the `opencode` repo, superseding `plans/plugin-hook-binding/` and `BR_20261201_plugin_hook_session_binding`), serving `baoserver` alongside `aiotcare`, `jewelcitypro`, and `linebotweb`. Wave 1A Mode A (Vertex `generateContent` relay for P1–P3, Assume-Breach Ed25519 auth) is **LIVE** (`1516f5e905` + `ee934b0a93` + `0dd666e503`); the agent-binding hook (P5) stays after user review and behind fleet P0. The paths above are baoserver's expectation, not the delivered shape.
- Because the delivery is external and late, the phase order puts `llm_direct` (§5.3) **first** (tasks.md P3). `cmsai_hook` is the **last** phase (tasks.md P5), blocked on that delivery. The adapter can be built against a local mock of the frozen contract (§5.1, §5.4); only its live acceptance waits.
- Risk R-1: a bound-session turn is a full LLM agent turn, typically several seconds to tens of seconds. With W = 12 s (D-10) the agent budget is ≈ 9 s, so short answers can arrive in time. Longer ones go through hold plus replay.

### 5.3 Adapter `llm_direct`: Vertex Gemini with tools (primary), OpenAI-compatible (secondary)

- User decision 2026-12-01/02 (Q-5, D-13, `Q2-gemini-cli-vertex-relay`, Wave 1A **LIVE** `wo=Q2-wave1a-live-baobao` commits `1516f5e905` + `ee934b0a93` + `0dd666e503`): **Vertex Gemini is the primary LLM**, routed through the **`cmsgw` External App Gateway Wave 1A (Mode A — Vertex `generateContent` Model Relay)** (`plans/gateway_external-agent-binding/` in `opencode`, superseding `plans/plugin-hook-binding/`). On `project-79748e66-c07c-48d1-b0b` (`raw.example.com` / org `sobraw`), GCP enforces org policy `constraints/iam.disableServiceAccountKeyCreation` (blocking SA JSON key creation); the user ruled (2026-12-02) to consume `opencode`'s `gemini-cli` provider directly via `cmsgw` Mode A rather than building bespoke GCP SA key plumbing. **Credential custody boundary (D-13, Assume-Breach Ed25519):** no GCP SA JSON key (`/etc/baoserver/gcp-sa.json`) and no SSH tunnel backdoor live on CT 510; Google OAuth refresh tokens (and CMSAI `~/.config/opencode/accounts.json`) never leave the CMSAI host. Instead, CT 510 generates an Ed25519 keypair locally, stores the private key at `/etc/baoserver/cmsgw-ed25519.key` (`0640 root:baoserver`, never leaves CT 510, never in git), and registers ONLY the PEM SPKI public key with `opencode` `ext_admin` (`auth_mode = "ed25519"`, shared across Vertex STT/TTS/LLM). **No automatic/silent project switching (D-13):** `cmsgw` Mode A pins `pinnedAccountId = "gemini-cli-subscription-raw-sob-com-tw--b0b"` (`project-79748e66-c07c-48d1-b0b`) with `autoRotate = false` and per-`accountId` OAuth refresh singleflight lock, failing closed on 429 (`EXT_QUOTA_EXCEEDED` + `Retry-After` daily quota circuit breaker) / 401 / billing / auth errors; switching to either backup GCP project (`gen-lang-client-0837410581` / `gen-lang-client-0857568615`) requires explicit verbal authorization from the user. The OpenAI-compatible `/v1/chat/completions` form stays documented as a secondary option behind the same adapter interface, selected by `agent.llm_direct.api = "vertex" | "openai"`.
- Live Wave 1A Mode A wire & auth contract:
  - **Endpoint:** `POST http://<cmsgw-host>:1080/api/v2/ext/baoserver/model/generateContent` (no SSH tunnel; LAN HTTP allowed ONLY from `/32` pinned IP `192.168.50.12/32`).
  - **Per-request signing headers:** `X-Ext-Client: baoserver`, `X-Ext-Ts` (±30 s window), `X-Ext-Nonce` (30 s replay cache), `X-Ext-Sig` (`base64url(ed25519_sig_64bytes)` over `METHOD\nPATH\nTS\nNONCE\nLOWERCASE_SHA256_HEX(RAW_BODY)`). `Cookie` headers are forbidden (`400 EXT_COOKIE_FORBIDDEN`).
  - **Envelope & limits:** request JSON `{"model": "<model>", "location": "us-central1"|"global", "body": { ... }}` (`tools[].functionDeclarations` minus OpenAI `type/function` wrapper, `stream=false` for the first cut); body/response cap `16 MiB`; upstream timeout `60 s` (`504 EXT_PROVIDER_TIMEOUT`); daily quota circuit breaker `429 EXT_QUOTA_EXCEEDED` + `Retry-After`. Measured availability on `project-79748e66-c07c-48d1-b0b` (2026-12-01 CMSAI read-only audit `WO_20261201_GEMINI_VERTEX_TTS_AUDIT`): `gemini-3-flash-preview` and `gemini-3.1-pro-preview` returned `HTTP 200` in `global` (`location = "global"`). **Do NOT configure `gemini-2.5-flash` or `gemini-2.5-pro` (non-TTS) for P3 on this project** — both returned `HTTP 404` on `project-79748e66-c07c-48d1-b0b`. The exact P3 model (`gemini-3-flash-preview` vs `gemini-3.1-pro-preview`) is chosen at P3 by latency.
- Budget: one LLM round plus at most one tool round, within `context.deadline_ms` (§4.3).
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

### 5.4 Asynchronous turn lifecycle (callback and poll, first-class)

Every adapter implements the same three operations, so the in-process `llm_direct` and the remote `cmsai_hook` behave identically toward the edge:

| Operation | `llm_direct` / `rules` / `echo` | `cmsai_hook` |
|---|---|---|
| `submit(AgentRequest) -> turn_id` | starts a worker task | `POST` ingress with the request |
| reply via **callback** | the worker task resolves the turn | the bound session `POST`s `{turn_id, reply}` to `/agent/reply` (bearer token) |
| reply via **poll** | `GET /agent/turns/<turn_id>` reads the store | baoserver polls the daemon's turn status if the daemon offers it (**UNKNOWN**); otherwise callback only |

```mermaid
stateDiagram-v2
  [*] --> submitted: submit(turn_id)
  submitted --> answered: reply before agent_deadline
  submitted --> pending: agent_deadline passed / filler 「稍等」 sent
  answered --> [*]: final result carries the reply
  pending --> stored: late reply arrives (callback or poll)
  pending --> expired: TTL 10 min, no reply
  stored --> delivered: next wake matches replay pattern
  stored --> expired: TTL 10 min
  delivered --> [*]
  expired --> [*]
```

- The turn store (`/srv/baoserver/state/turns.sqlite`) keeps `turn_id`, `device_id`, state, timestamps and the reply. A restart does not lose a pending turn.
- A duplicate callback for the same `turn_id` is idempotent. A callback for an unknown or expired `turn_id` returns 404 and is logged as `late_orphan`.
- `/agent/reply` and `/agent/turns/*` are served only on the admin listener (`192.168.50.12:8121`), never on the device-facing ports, and require the callback token.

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
| `vertex_gemini` | STT, TTS | Gemini on Vertex (first test, user decision), called via **LIVE** `cmsgw` External App Gateway Wave 1A Mode A Vertex Relay (`wo=Q2-wave1a-live-baobao`, `1516f5e905` + `ee934b0a93` + `0dd666e503`: `POST http://<cmsgw-host>:1080/api/v2/ext/baoserver/model/generateContent`, `pinnedAccountId = "gemini-cli-subscription-raw-sob-com-tw--b0b"`, `project-79748e66-c07c-48d1-b0b` / `raw.example.com`, `autoRotate = false`, per-`accountId` OAuth refresh singleflight lock) using Assume-Breach `auth_mode = "ed25519"`: local CT 510 keypair with private key at `/etc/baoserver/cmsgw-ed25519.key` (`0640 root:baoserver`, never leaves CT 510; only PEM SPKI public key registered in `opencode` `ext_admin`), per-request `X-Ext-Client`/`X-Ext-Ts`/`X-Ext-Nonce`/`X-Ext-Sig` headers, no `Cookie` (`400 EXT_COOKIE_FORBIDDEN`), LAN HTTP allowed ONLY from `192.168.50.12/32`. No GCP SA JSON key (`constraints/iam.disableServiceAccountKeyCreation`), no SSH tunnel backdoor on CT 510, and Google OAuth refresh tokens never leave the CMSAI host. Live Mode A envelope & limits: `{"model", "location": "us-central1"|"global", "body"}`, body/response cap `16 MiB`, upstream timeout `60 s` (`504 EXT_PROVIDER_TIMEOUT`), daily quota circuit breaker `429 EXT_QUOTA_EXCEEDED` + `Retry-After`; fail-closed, never auto-switches to `gen-lang-client-0837410581` / `gen-lang-client-0857568615` (D-13) | **STT / Audio:** an audio-in prompt that returns the transcript only; `gemini-3-flash-preview` and `gemini-3.1-pro-preview` returned `HTTP 200` in `global` (`gemini-2.5-flash` / `gemini-2.5-pro` non-TTS returned `HTTP 404` and must not be configured). **TTS (measured `WO_20261201_GEMINI_VERTEX_TTS_AUDIT`, 2026-12-01):** `gemini-2.5-flash-preview-tts` (recommended low-latency primary) and `gemini-2.5-pro-preview-tts` (highest quality) both returned `HTTP 200` in `us-central1` and `global`, outputting `audio/L16;codec=pcm;rate=24000` (`responseModalities: ["AUDIO"]`, `prebuiltVoiceConfig.voiceName`); decoded/resampled to 16 kHz mono and encoded to Kratos Opus (`codec/kratos_opus.py`). Cloud Text-to-Speech API `cmn-TW` returned only 6 voices (3 WaveNet; no Chirp/Neural2 for `cmn-TW`) |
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

## 10. Deployment: LXC on asuspve (decision D-8, resolved 2026-12-01)

Provisioned (G-PVE done, user Q-3):

| Item | Value |
|---|---|
| Container | CT 510 `baoserver` on asuspve (`192.168.50.87`) |
| Address | `192.168.50.12`, router fixed lease, router DNS name `baoserver` |
| Size | 4 cores, 3 GiB RAM |
| rootfs | `local-lvm`, 16G |
| Data | `mp0` on `local-lvm`, 10G, mounted at `/srv/baoserver` |

- Data volume layout: `/srv/baoserver/models/` (SenseVoice, vits-aishell3), `/srv/baoserver/state/` (turns.sqlite, sessions), `/srv/baoserver/log/`. Code and venv on the rootfs under `/opt/baoserver`.
- **Model staging.** Anything larger than about 100 MB is staged through `rawdb` (`/mnt/rawdb` on the PVE host), then copied into `/srv/baoserver/models/`, never through PVE `/` (asuspve red line, `AGENTS.md` §2.5). The exact transfer (bind mount or `pct push` from rawdb) is agreed with wuyangadmin at task 4.2.
- RAM is 3 GiB. Loading SenseVoice and sherpa-onnx together is tight, so only the **selected** providers are loaded (lazy load). P1/P2 record the RSS of each provider worker.
- Host hygiene: remove `exim4` (Debian default MTA, unused). No Docker; a Python 3.12 venv run by systemd.
- **Listeners.** The service runs as the non-root user `baoserver` with `AmbientCapabilities=CAP_NET_BIND_SERVICE` and binds **443, 80, 8888 and 8003 directly** on `192.168.50.12`. No portproxy sits in front of the LXC.
- **How the mux handles four listeners.** `serve_mux` today binds one socket (`server/replica/mux.py:53`). baoserver changes it to take a list of `(addr, port)` and opens one listening socket plus one accept thread per port, all sharing the same per-connection handler. Routing does not depend on the port and is unchanged: first byte `0x16` → TLS (SNI offers ALPN h2 only to `jp-h2asr`, `mux.py:48-51`), else plain HTTP/1.1, then Host/path routing (`mux.py:17-30`). The local port is logged as `lport` for diagnosis only. So behaviour is identical whether traffic arrives on four ports (cutover B) or on one (portproxy emergency path). An optional fifth listener `:8120` (config `emergency_8120`, off by default) serves that emergency path.

## 11. Network cutover (decision D-9, amended: B directly)

User decision 2026-12-01 (Q-4): **cut over with B directly.** Option A (Windows portproxy) remains only as the emergency rollback path.

| Option | Device change | Path | Role |
|---|---|---|---|
| **B. Speaker `/system/etc/hosts` → `192.168.50.12`** | su remount write (G-DEV) | speaker → LXC:{443,80,8888,8003} | **The cutover.** One hop, no Windows dependency |
| A. Windows portproxy | only restoring the `.10` hosts | speaker → 192.168.50.10:{443,80,8888,8003} → WSL replica:8120 (or LXC:8120 with `emergency_8120`) | **Emergency rollback only** |

Cutover procedure (task 4.5):
- Same discipline as `scripts/device/r1-step2.sh` (fail closed, pinned artifacts, read-only preflight, trap rollback, temp cleanup), with a new pinned artifact set: `hosts.new` mapping the six jp-* names to `192.168.50.12`. The CA `1bbc61a8.0` is already installed and stays valid, because the leaf SAN lists names, not IPs.
- r1-step2.sh's preflight expects the stock hosts and an absent CA, so it cannot run as-is. A variant is needed (`R1S2_MODE=repoint`, or a new `scripts/device/hosts-repoint.sh`) whose preflight expects: hosts == the current `.10` file (md5 from `work/device/r1-step2-20261130T155442Z/`), CA **present** with our md5, `/system` ro, health baseline.
  1. Back up the current `.10` hosts to `/data/local/baobao-failover/pre-112/hosts`, md5 read-back.
  2. Remount rw; cp, `chown root:root`, `chmod 644`, `chcon u:object_r:system_file:s0`; remount ro.
  3. Verify md5 and the health baseline.
  4. A trap restores `pre-112/hosts` on any failure after the first write.
- The CA is not touched. `/data/local/baobao-failover/orig/hosts` (stock) is kept.
- Android DNS cache for hosts-file entries on API 22 is **UNVERIFIED**; the receipt records when the first connection reaches the LXC, and the app is not restarted.

Emergency rollback (target: speaker working again within 5 min):
1. `ROLLBACK=1` on the repoint script restores `pre-112/hosts` (acts only if hosts == the `.112` file).
2. The user runs `win-portproxy.ps1 -Action Add` (DD-15) towards a running WSL replica on 8120, or towards `192.168.50.12:8120` with `emergency_8120` enabled.
3. Full uninstall back to stock stays the existing R1 step-2 rollback (`docs/device-access.md` §3).

## 12. Config layout

```
/etc/baoserver/              # 0750 root:baoserver; secrets live here (user decision), NOT in git
  baoserver.toml             # non-secret; template tracked as deploy/baoserver.toml.example
  rules.json                 # business table + canned replies (from server/replica/rules.json)
  cmsgw-ed25519.key          # 0640 root:baoserver; CT 510-local Ed25519 private key for Mode A Assume-Breach auth (D-13); never leaves CT 510; only PEM SPKI public key registered in opencode ext_admin; shared by Vertex STT/TTS/LLM (Q-5)
  cmsai-hook.token           # 0640; generic plugin-hook ingress token (P5, cmsgw Wave 1B)
  agent-callback.token       # 0640; token presented on /agent/reply
  weather.key                # 0640
  tls/leaf-chain.pem, tls/leaf.key   # 0640; replica leaf, the CA key never leaves the build host
/opt/baoserver/              # code + venv (rootfs)
/srv/baoserver/models/       # mp0: SenseVoice, vits-aishell3 (staged via rawdb)
/srv/baoserver/state/        # turns.sqlite (§5.4), sessions
/srv/baoserver/log/          # baoserver.jsonl (scrubbed) + error.jsonl
```

`baoserver.toml` (shape):

```toml
[listen]   addrs = ["192.168.50.12:443", "192.168.50.12:80", "192.168.50.12:8888", "192.168.50.12:8003"]
           emergency_8120 = false        # optional 5th listener for the portproxy rollback path
           admin = "192.168.50.12:8121" # /healthz /readyz /agent/reply /agent/turns
[device]   default_id = "bao-01"; locale = "zh-TW"
           final_time_out_ms = 12000     # what the device uses (D-10); 6000 if not written or reverted
           send_margin_ms = 1500
[cmsgw]    endpoint = "http://<cmsgw-host>:1080/api/v2/ext/baoserver/model/generateContent"
           auth_mode = "ed25519"
           client_id = "baoserver"
           private_key_file = "/etc/baoserver/cmsgw-ed25519.key"
           pinned_account_id = "gemini-cli-subscription-raw-sob-com-tw--b0b"   # D-13: autoRotate=false on cmsgw; project-79748e66-c07c-48d1-b0b (raw.example.com)
           timeout_s = 60                # Wave 1A upstream timeout 60 s (504 EXT_PROVIDER_TIMEOUT); body/response cap 16 MiB
[stt]      provider = "vertex_gemini"    # | sensevoice_local | canned; location = "global"; model = "gemini-3-flash-preview" (never 2.5 non-TTS)
[tts]      provider = "vertex_gemini"    # | sherpa_vits | tone; location = "us-central1"; model = "gemini-2.5-flash-preview-tts" (or 2.5-pro-preview-tts; us-central1 | global)
[agent]    adapter = "llm_direct"        # | cmsai_hook | rules | echo
           session_idle_s = 120; late_ttl_s = 600   # agent deadline computed per turn (§4.3)
[agent.llm_direct]  api = "vertex"; location = "global"; model = "gemini-3-flash-preview"   # or gemini-3.1-pro-preview; never gemini-2.5-flash / 2.5-pro (404); api = "openai" is secondary
[agent.llm_openai]  base_url = "<llm_base_url>"; model = "<model>"; key_file = "/etc/baoserver/llm.key"
[agent.cmsai_hook]  ingress = "<daemon_hook_url>"; token_file = "/etc/baoserver/cmsai-hook.token"
                    reply_token_file = "/etc/baoserver/agent-callback.token"
[log]      dir = "/srv/baoserver/log"; scrub = true; transcripts = false
```

Secrets are read only from the files named in `*_file` keys at start-up. Start-up refuses to run if a secret file is world-readable. The config never inlines a secret. **Credential custody boundary (D-13, Assume-Breach Ed25519):** CT 510 generates its own Ed25519 keypair, keeps the private key at `/etc/baoserver/cmsgw-ed25519.key` (`0640 root:baoserver`, never leaves CT 510, never in git), and registers ONLY the PEM SPKI public key with `opencode` `ext_admin` for Wave 1A Mode A Vertex Relay (`pinnedAccountId = "gemini-cli-subscription-raw-sob-com-tw--b0b"`, `autoRotate = false`, `X-Ext-Client: baoserver`, `X-Ext-Ts`/`X-Ext-Nonce`/`X-Ext-Sig`, `Cookie` forbidden). Because `constraints/iam.disableServiceAccountKeyCreation` blocks SA JSON keys on `project-79748e66-c07c-48d1-b0b`, no GCP SA JSON key and no SSH tunnel backdoor exist on CT 510; Google OAuth refresh tokens and CMSAI `~/.config/opencode/accounts.json` never leave the CMSAI host. `leak_guard.py` is extended to scan `baoserver/`, `deploy/` and `plans/baoserver/`.

## 13. Operations

- **systemd unit** `baoserver.service`: `Type=simple`, `User=baoserver`, `ExecStart=/opt/baoserver/venv/bin/python -m baoserver --config /etc/baoserver/baoserver.toml`, `Restart=on-failure`, `RestartSec=2`, `AmbientCapabilities=CAP_NET_BIND_SERVICE`, `CapabilityBoundingSet=CAP_NET_BIND_SERVICE`, `ProtectSystem=strict`, `ReadWritePaths=/srv/baoserver/state /srv/baoserver/log`, `ReadOnlyPaths=/srv/baoserver/models /etc/baoserver`, `NoNewPrivileges=yes` (does not block ambient caps set by systemd), `PrivateTmp=yes`, `LimitNOFILE=4096`. The sherpa or SenseVoice workers are child processes of the same unit.
- **Health**: `GET http://192.168.50.12:8121/healthz`, on a separate admin port bound to the LAN only, returns `{status, uptime_s, build, providers:{stt,tts,agent: {name, last_ok_at, last_error}}, turns_24h, errors_24h}`. The checks are: all four device-facing listeners accepting, pending turns older than `late_ttl_s` count as errors, TLS leaf not expiring within 30 days, each selected provider's last probe at most 10 min old (a probe synthesizes 「測試」 and transcribes a stored 1 s clip). `/readyz` fails if any selected provider failed its last probe. The probe never switches provider.
- **Logs**: JSONL with the scrubbing rules of `server/replica/front.py:24-38` (keys and shapes only, no values of params, sign or tokens; transcripts are logged only if `log.transcripts=true`). `logrotate` runs daily, keeps 14 files, compresses with `copytruncate`, path `/srv/baoserver/log/*.jsonl`. An error line is written for every provider or agent failure, with `kind`, `provider`, `turn_id` and an error class.
- **Metrics in the log**: per turn `t_end→stt`, `stt→agent`, `agent→final`, TTS first-chunk latency, `deadline_hit`.

## 14. Risks

| ID | Risk | Mitigation |
|---|---|---|
| R-1 | Agent (especially a CMSAI bound session) exceeds the agent budget (≈ 9 s at W = 12 s) | Async lifecycle with filler 「稍等」 + replay (§4.3, §5.4). `llm_direct` lands first |
| R-2 | Vertex Gemini STT is batch-only, so the latency is too high | Measure in P1. SenseVoice local is selectable (by config, not by fallback) |
| R-3 | The generic `answer.type T` fallback is not proven live | P1 acceptance. The weather carrier is the reserve shape |
| R-4 | Multi-chunk h2tts never exercised. Decoder state across chunks unknown | P2 acceptance with 1-, 2- and 5-chunk texts |
| R-5 | No server-triggered follow-up listening; a late answer can only ride the next wake | Context-only multi-turn. Test `single_round_end_flag=0` in P3 |
| R-6 | One directive per turn, so commands and speech conflict | The mapper sends the first command and logs the rest |
| R-7 | Cutover B is a `/system` write; a bad hosts file cuts the speaker off | Fail-closed repoint script with trap rollback to the `.10` file; emergency path A (§11) |
| R-8 | No automatic fallback means a provider outage silences the speaker | `/readyz` alerting, plus a fixed local error line spoken from the tone backend ("服務暫時有問題") |
| R-9 | 3 GiB RAM is tight with SenseVoice and sherpa-onnx both loaded | Lazy-load only the selected providers; RSS measured in P1/P2 |
| R-10 | Vertex TTS sample rate is 24 kHz | Resampling to 16 kHz before the Opus encoder. Wrong rate = 1009 (`docs/reverse-engineering/pitfalls.md`) |
| R-11 | The TLS leaf expires | Health check warns 30 days ahead. Re-issue from the existing CA |
| R-12 | Up to ~10.5 s of silence before the filler when W = 12 s | Accepted (user Q-6); measured in the latency report |
| R-13 | An app-data reset silently returns W to 6 s and baoserver over-runs it | D-10 receipt records the logcat marker; soak checks logcat for `10022`; config set back by hand |
| R-14 | The CMSAI generic hook is late or ships a different shape | Frozen turn contract (§5.1); `cmsai_hook` is a thin transport adapter built against a mock; phase is last and blocked |
| R-15 | The D-10 `:asr` kill-and-write races the app's own `commit()` or `:asr` does not restart | Kill first, write, then verify the logcat marker; power-cycle is the recovery; trap rollback |

## 15. Decisions summary

- D-1: package `baoserver/`, freeze `server/replica`.
- D-2: agent deadline computed per turn from `final_time_out_ms` (≈ 9 s at W = 12 s); on a miss, filler 「稍等」 + replay on the next wake.
- D-3: `cmsai_hook` targets the unified `cmsgw` External App Gateway ("plugin hook ↔ agent session" binding in `opencode` `plans/gateway_external-agent-binding/`, superseding `plans/plugin-hook-binding/` / `BR_20261201_plugin_hook_session_binding`); asynchronous callback/poll; last phase, blocked on external delivery.
- D-4: providers by config, no automatic fallback.
- D-5: free-form answers as `answer.type T` on `domain=chat` / `intent=chat_reply`.
- D-6: sentence-split multi-chunk h2tts.
- D-7: server-side multi-turn context.
- D-8: CT 510 at 192.168.50.12, venv + systemd, non-root with `CAP_NET_BIND_SERVICE`, four direct listeners, secrets in `/etc/baoserver`, exim4 removed.
- D-9: cutover B directly (hosts → `.112`); A (portproxy) is the emergency rollback only.
- D-10: device pref `asr_prefer.xml` `final_time_out` = 12 000 (G-DEV, revertable).
- D-11: `llm_direct` uses Vertex Gemini via `cmsgw` Mode A Vertex Relay (`D-13`); OpenAI-compatible is secondary.
- D-12: the turn contract is frozen: inbound `{turn_id, device, session, transcript, context}`, reply `{speak_text, commands[], session}`; every adapter is asynchronous (§5.4).
- D-13: primary GCP project is `project-79748e66-c07c-48d1-b0b` (`raw.example.com` / org `sobraw`), which enforces `constraints/iam.disableServiceAccountKeyCreation`. User ruled (2026-12-02, aligned via `opencode` `Q2-gemini-cli-vertex-relay`) to consume `opencode`'s `gemini-cli` provider directly through the unified `cmsgw` External App Gateway Wave 1A Mode A Vertex Relay (`plans/gateway_external-agent-binding/`, **LIVE** `wo=Q2-wave1a-live-baobao`, commits `1516f5e905` + `ee934b0a93` + `0dd666e503`) instead of bespoke SA key plumbing. Mode A pins `pinnedAccountId = "gemini-cli-subscription-raw-sob-com-tw--b0b"` with `autoRotate = false` and per-`accountId` OAuth refresh singleflight lock: fail-closed on any 429 (`EXT_QUOTA_EXCEEDED` + `Retry-After`) / 401 / quota / billing / auth error; never auto-switches to backup GCP projects (`gen-lang-client-0837410581` / `gen-lang-client-0857568615`) without explicit verbal user authorization. Custody boundary (**Assume-Breach Ed25519**, `auth_mode = "ed25519"`): CT 510 generates an Ed25519 keypair locally, stores the private key at `/etc/baoserver/cmsgw-ed25519.key` (`0640 root:baoserver`, never leaves CT 510, never in git), and registers ONLY the PEM SPKI public key in `opencode` `ext_admin` (zero private key sharing); no GCP SA JSON key (`/etc/baoserver/gcp-sa.json`), no SSH tunnel backdoor, and Google OAuth refresh tokens / CMSAI `~/.config/opencode/accounts.json` never leave the CMSAI host. Live Wave 1A Mode A contract: `POST http://<cmsgw-host>:1080/api/v2/ext/baoserver/model/generateContent` (LAN HTTP allowed ONLY from `/32` pinned IP `192.168.50.12/32`), headers `X-Ext-Client: baoserver`, `X-Ext-Ts` (±30 s window), `X-Ext-Nonce` (30 s replay cache), `X-Ext-Sig` (`base64url(ed25519_sig_64bytes)` over `METHOD\nPATH\nTS\nNONCE\nLOWERCASE_SHA256_HEX(RAW_BODY)`), `Cookie` forbidden (`400 EXT_COOKIE_FORBIDDEN`), request JSON `{"model": "<model>", "location": "us-central1"|"global", "body": { ... }}`, body/response cap `16 MiB`, upstream timeout `60 s` (`504 EXT_PROVIDER_TIMEOUT`). Measured model availability (`WO_20261201_GEMINI_VERTEX_TTS_AUDIT`, 2026-12-01): TTS `gemini-2.5-flash-preview-tts` (recommended low-latency primary) / `gemini-2.5-pro-preview-tts` (highest quality) in `us-central1` and `global` (`audio/L16;codec=pcm;rate=24000`, `responseModalities: ["AUDIO"]`, `prebuiltVoiceConfig.voiceName`; Cloud TTS `cmn-TW` has only 6 voices / 3 WaveNet, no Chirp/Neural2); LLM/Audio `gemini-3-flash-preview` / `gemini-3.1-pro-preview` in `global` (`gemini-2.5-flash` / `gemini-2.5-pro` non-TTS returned `HTTP 404` on this project and must not be configured).
