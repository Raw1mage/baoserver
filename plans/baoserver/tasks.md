# Tasks: baoserver

> Every phase ends with a **live acceptance test on the real speaker** (192.168.50.64), and its receipt goes under `work/baoserver/<phase>-<UTC>/receipt.json`. Each `- [x]` names its artifact. Gates: G-DEV (device write, recorded user approval), G-NET (Windows/router, run by the user), G-EXT (external delivery from the CMSAI owner). G-PVE is done (CT 510, design §10).
>
> Phase order (amended 2026-12-01/02): P0 → P1 → P2 → **P3 `llm_direct` (Vertex)** → **P4 LXC + cutover B** → **P5 `cmsai_hook` (last, blocked on G-EXT)** → P6 retire replica. P5 can run whenever its delivery lands after P4; nothing before it depends on it. Vertex STT/TTS/LLM (P1–P3) consume `opencode`'s `gemini-cli` provider via **`cmsgw` Wave 1A Mode A Vertex Relay** (**LIVE** `wo=Q2-wave1a-live-baobao`, Assume-Breach Ed25519 via `/etc/baoserver/cmsgw-ed25519.key`; `plans/gateway_external-agent-binding/` in `opencode`; D-13).
>
> Stock-feature restoration roadmap (waves W1–W4, per-feature carriers and sources): [feature-matrix.md](feature-matrix.md).

## P0. Package and wire-compatibility (no behaviour change)

- [x] 0.1 Create the `baoserver/` package, seeded from `server/replica/` per design §3. `server/replica/` stays frozen (`5bec361`) — artifact: baoserver/
- [x] 0.2 Add a config loader (`/etc/baoserver/baoserver.toml`, secret files under `/etc/baoserver/`, design §12). Startup refuses to run if any secret file is world-readable (`5bec361`) — artifact: baoserver/core/config.py
- [x] 0.3 Make the mux take a list of listeners (design §10). One socket and one accept thread per port, the same handler, `lport` logged (`5bec361`) — artifact: baoserver/edge/mux.py
- [x] 0.4 Extract the Kratos Opus codec (encode + decode-to-PCM) with unit tests: round-trip, plen ≤ 320, `44 00 00 00` header (`5bec361`) — artifact: baoserver/codec/kratos_opus.py
- [x] 0.5 Add the `/healthz` and `/readyz` endpoints on the admin listener (design §13; `5bec361`) — artifact: baoserver/ops/health.py
- [x] 0.6 Wire gate: `check_vectors.py` TV-1..TV-12 against baoserver in WSL (`5bec361`, 13/13 mux + 12/12 roles) — artifact: work/baoserver/P0/vectors-receipt.json
- [x] **P0 live acceptance**: superseded directly by P4 CT 510 cutover (`work/baoserver/P4/receipt.json`, volume 5→3) and W1a live-verified (`a33d3eb`, `5d56c58`, `work/baoserver/W1a/receipt.json`) — artifact: work/baoserver/P4/receipt.json

## P1. Real STT + free-form spoken answer (echo agent)

- [ ] 1.1 Build the STT registry (design §6) with providers `vertex_gemini` (via live `cmsgw` Wave 1A Mode A Vertex Relay `POST http://<cmsgw-host>:1080/api/v2/ext/baoserver/model/generateContent`, Assume-Breach `auth_mode = "ed25519"` using `/etc/baoserver/cmsgw-ed25519.key`, `pinnedAccountId = "gemini-cli-subscription-raw-sob-com-tw--b0b"`, `autoRotate = false`, `location = "global"`, `gemini-3-flash-preview`; no GCP SA JSON key per `constraints/iam.disableServiceAccountKeyCreation`), `sensevoice_local` and `canned`. No fallback and no GCP project switching (D-4, D-13); failure stops and logs `provider_error` — artifact: baoserver/providers/stt/
- [ ] 1.2 Decode the h2asr uplink to PCM and feed the selected STT. Log `stt_ms`, `audio_ms` and `transcript_len`, never the text at info level — artifact: baoserver/edge/h2asr.py
- [x] 1.3 Build the reply mapper: `speak_text` → `domain=chat`, `intent=chat_reply`, `answer.type T` (design §7). Commands map per design §5.1 (`0899708`, offline/unit-verified; live speaker `T`-path acceptance pending P1) — artifact: baoserver/core/mapper.py
- [x] 1.4 Build the agent registry on the frozen turn contract (design §5.1, D-12) and the async lifecycle with the turn store (design §5.4). Providers `rules` and `echo` (`0899708`, offline/unit-verified) — artifact: baoserver/agent/, baoserver/core/turns.py
- [ ] 1.5 Measure the latency and worker RSS of each STT provider on 20 recorded utterances (P50/P95) — artifact: work/baoserver/P1/stt-latency.json
- [ ] **P1 live acceptance**: with `agent=echo` and `stt=vertex_gemini`, the speaker repeats a free-form sentence ("今天天氣很好") in Mandarin. Run 5 utterances; at least 4/5 must be spoken. Repeat with `stt=sensevoice_local`. Zero `10022`. This verifies D-5, the unregistered-intent `T` path — artifact: work/baoserver/P1/receipt.json

## P2. TTS providers + long answers

- [x] 2.1 Build the TTS registry with `vertex_gemini` (`gemini-2.5-flash-preview-tts` primary / `gemini-2.5-pro-preview-tts`, `us-central1`/`global`, `audio/L16;codec=pcm;rate=24000` transcoded to 16 kHz mono → Kratos Opus) and `sherpa_vits`. No fallback and no GCP project switching (D-4, D-13); failure returns JSON `err_no` and logs `provider_error` (offline implementation & 33/33 unit tests committed `1d8231b`, `cmsgw` TTS relay mode wired `0d971b3`; live Wave 1A Mode A is now shipped with Assume-Breach Ed25519 via `/etc/baoserver/cmsgw-ed25519.key`, aligning `vertex_transport` signing + CT 510 live acceptance pending P2 live run) — artifact: baoserver/providers/tts/
- [x] 2.2 Multi-chunk h2tts per design §8: sentence split, state keyed by `sn`, `idx 1..N-1, -N`, `tts_chunk_late` at 8 s (`1d8231b`) — artifact: baoserver/edge/h2tts.py
- [x] 2.3 Unit vectors for multi-chunk (N=1, 2, 5), the GBK length cap and an empty `tex` (`1d8231b`, `22/22` vectors) — artifact: work/baoserver/P2/vectors-receipt.json
- [ ] **P2 live acceptance**: pending `cmsgw` Mode A Ed25519 client alignment + CT 510 live run — a rules reply of about 300 characters (5+ chunks) is spoken completely and in order, first with `tts=vertex_gemini`, then with `tts=sherpa_vits`. The gap between chunks is under 1 s, both by ear and in the log. Zero `1009`/`1011`. Record whether each chunk needs its own `44 00 00 00` header (resolves the design §8 UNVERIFIED) — artifact: work/baoserver/P2/receipt.json

## P3. Agent `llm_direct`: Vertex Gemini with tools, plus the device deadline window

- [x] 3.1 `llm_direct` adapter on the frozen contract (D-12). `api="vertex"` is primary: native `generateContent` + `functionDeclarations` passthrough (design §5.3) via live `cmsgw` Wave 1A Mode A Vertex Relay (`POST http://<cmsgw-host>:1080/api/v2/ext/baoserver/model/generateContent`, Assume-Breach `auth_mode = "ed25519"` via `/etc/baoserver/cmsgw-ed25519.key`, `pinnedAccountId = "gemini-cli-subscription-raw-sob-com-tw--b0b"`, `autoRotate = false`, `location = "global"`, `gemini-3-flash-preview` / `gemini-3.1-pro-preview`; never `gemini-2.5-flash` / `gemini-2.5-pro`; no GCP SA JSON key per `constraints/iam.disableServiceAccountKeyCreation`, D-13). `api="openai"` is secondary and covered by unit tests only. Allow one tool round within `context.deadline_ms` (offline implementation & unit tests committed `d03868a` + `0d971b3`; Ed25519 signing header alignment + live CT 510 run remain for P3 live acceptance) — artifact: baoserver/agent/llm_direct.py
- [x] 3.2 `get_weather` tool, executed on the server; the API key is read from `/etc/baoserver/weather.key` (offline implementation & unit tests committed `d03868a` + `0d971b3`) — artifact: baoserver/agent/tools/weather.py
- [x] 3.3 Deadline policy D-2 on the async lifecycle (design §4.3, §5.4): per-turn `agent_deadline` from `device.final_time_out_ms`, filler line 「稍等」, late answer stored for 10 min, replay on 「剛剛呢」 (offline implementation & unit tests committed `d03868a` + `0d971b3`) — artifact: baoserver/core/conversation.py
- [ ] 3.4 G-DEV D-10: write `final_time_out` = 12000 into `asr_prefer.xml` with the new fail-closed `scripts/device/asr-pref.sh` (design §4.4: preflight, backup to `/data/local/baobao-failover/orig/`, kill `:asr`, write, verify the logcat marker `init final time out value:12000`, trap rollback, `ROLLBACK=1`). Add a ledger entry in `docs/device-access.md` §3. Needs its own work order and a recorded user approval (script `scripts/device/asr-pref.sh` prepped & offline-tested `6fabeac`; live G-DEV execution remains pending) — artifact: work/device/asr-pref-<UTC>/result.json
- [ ] 3.5 Multi-turn context (design §9), plus one probe of `single_round_end_flag=0` (does the mic stay open?) — artifact: work/baoserver/P3/multiturn-probe.json
- [ ] 3.6 Latency report over 30 turns: P50/P95 from end of speech to final result, and the filler rate. P95 must stay below `final_time_out_ms − send_margin_ms` — artifact: work/baoserver/P3/latency.json
- [ ] **P3 live acceptance** (still on WSL behind the portproxy):
  - Free-form Q&A: 5 questions, ≥ 4/5 spoken without the filler.
  - "把音量調大", through a tool call, changes the volume.
  - "明天台北天氣" speaks a real forecast.
  - "藍牙打開" makes the speaker discoverable.
  - A follow-up "那後天呢" is answered in context.
  - One forced-slow turn (test hook delays the agent past the deadline) speaks 「稍等」, and the following 「剛剛呢」 speaks the stored answer.
  - Zero `10022` in logcat.
  - artifact: work/baoserver/P3/receipt.json

## P4. Deploy on CT 510 + cutover B

- [x] 4.1 G-PVE: done (CT 510 `baoserver`, 192.168.50.12, router lease and DNS name `baoserver`, 4 cores / 3 GiB, rootfs local-lvm 16G, mp0 local-lvm 10G at `/srv/baoserver`) — artifact: none (recorded approval)
- [x] 4.2 LXC provisioning:
  - user `baoserver`
  - venv at `/opt/baoserver`
  - remove `exim4` (exim4 absent; postfix purged so port 25 closed)
  - models staged directly from WSL into `/srv/baoserver/models/` (on CT `mp0` `local-lvm`, never PVE `/`; officer decision in `B4-baoserver-P4-deploy-cutover`, replacing `rawdb` staging)
  - artifact: deploy/lxc/README.md
- [x] 4.3 systemd unit (non-root, `AmbientCapabilities=CAP_NET_BIND_SERVICE`, four direct listeners 443/80/8888/8003 plus admin 8121), logrotate for `/srv/baoserver/log` (`HealthTracker` built-in periodic probes; separate timer not added) — artifact: deploy/systemd/baoserver.service, deploy/logrotate/baoserver, deploy/baoserver.toml.example
- [x] 4.4 Place the secrets at runtime under `/etc/baoserver/` (TLS leaf/key + config/rules; mode 0640 root:baoserver; `cmsgw-ed25519.key` and `weather.key` deferred to P1–P3 deployment). `leak_guard.py` reports 0 hits over the repo — artifact: work/baoserver/P4/leak-guard.txt
- [x] 4.5 G-DEV cutover B: repoint the speaker `/system/etc/hosts` from `.10` to `192.168.50.12` with a fail-closed `scripts/device/hosts-repoint.sh` (design §11):
  - Preflight expects the `.10` hosts and our CA present.
  - Back up to `/data/local/baobao-failover/pre-112/hosts`.
  - A trap rollback restores the `.10` file.
  - Add a ledger entry in `docs/device-access.md` §3.
  - Emergency path A (Windows portproxy, run by the user) is documented, not executed.
  - artifact: work/device/hosts-repoint-20261201T102321Z/result.json
- [ ] **P4 live acceptance**: with the WSL replica stopped and the Windows portproxy unused, P0-behaviour cutover on CT 510 verified (SenseVoice ASR + sherpa TTS `tts_speed=1.25` + volume 5→3 + `systemctl restart` + `sudo reboot` recovery ≤ 10 s + `/readyz` green — receipt: `work/baoserver/P4/receipt.json`); remaining P3 scenario and `ROLLBACK=1` dry-run deferred until P1–P3 land — artifact: work/baoserver/P4/receipt.json

## P5. Agent `cmsai_hook`: generic CMSAI plugin-hook binding (LAST; blocked on G-EXT)

- [ ] 5.1 G-EXT: the CMSAI side delivers the unified **`cmsgw` External App Gateway** "plugin hook ↔ agent session" binding (`plans/gateway_external-agent-binding/` in `opencode`, superseding `plans/plugin-hook-binding/` / `BR_20261201_plugin_hook_session_binding`; ETA after user review and behind their fleet P0) — artifact: none (external delivery)
- [x] 5.2 Build the `cmsai_hook` adapter against a local mock of the frozen contract (inbound `{turn_id, device, session, transcript, context}`, reply `{speak_text, commands[], session}`). It is a thin transport layer: ingress POST, `/agent/reply` callback and polling if offered, `turn_id` correlation, bearer tokens from `/etc/baoserver/` (offline skeleton & unit tests committed `75e4929`; transport adaptation to delivered Wave 1B shape stays in 5.3) — artifact: baoserver/agent/cmsai_hook.py
- [ ] 5.3 Adapt the transport to the delivered shape. The turn contract does not change; a change to it needs a new decision — artifact: baoserver/agent/cmsai_hook.py
- [ ] 5.4 Bind plugin id `bao` to a dedicated agent session (never `★main`), using the delivered binding command — artifact: work/baoserver/P5/binding.json
- [ ] **P5 live acceptance**: with `agent.adapter = "cmsai_hook"`, a question reaches the bound session and its answer is spoken, either directly or through 「稍等」 followed by replay. A follow-up refers to the previous turn. "音量調到三" still changes the volume. Switching back to `llm_direct` is one config change plus a restart — artifact: work/baoserver/P5/receipt.json

## P6. Retire server/replica

- [ ] 6.1 Move `server/replica/` to `server/.history/replica/` (or tag it) after 7 days of P4 operation with `agent_deadline` ≤ 20 % and zero `10022` — artifact: none (git tag)
- [ ] 6.2 Update `docs/architecture.md` and `docs/device-access.md` to baoserver — artifact: docs/architecture.md
