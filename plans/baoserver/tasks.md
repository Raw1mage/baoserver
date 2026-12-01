# Tasks: baoserver

> Every phase ends with a **live acceptance test on the real speaker** (192.168.50.64), and its receipt goes under `work/baoserver/<phase>-<UTC>/receipt.json`. Each `- [x]` names its artifact. Gates: G-DEV (device write), G-NET (router/Windows), G-PVE (asuspve storage, wuyangadmin), G-CMSAI (CMSAI-side change). No phase writes to the device unless a recorded approval exists.

## P0. Package and wire-compatibility (no behaviour change)

- [ ] 0.1 Create the `baoserver/` package, seeded from `server/replica/` per design §3. `server/replica/` stays frozen — artifact: baoserver/
- [ ] 0.2 Add a config loader (`/etc/baoserver/baoserver.toml` + `secrets.env`, design §12). Startup refuses to run if any secret file is world-readable — artifact: baoserver/core/config.py
- [ ] 0.3 Extract the Kratos Opus codec (encode + decode-to-PCM) with unit tests: round-trip, plen ≤ 320, `44 00 00 00` header — artifact: baoserver/codec/kratos_opus.py
- [ ] 0.4 Add the `/healthz` and `/readyz` endpoints (design §13) — artifact: baoserver/ops/health.py
- [ ] 0.5 Wire gate: `check_vectors.py` TV-1..TV-12 against baoserver in WSL — artifact: work/baoserver/P0/vectors-receipt.json
- [ ] **P0 live acceptance**: swap the WSL process from replica to baoserver (same port 8120, no other change). The existing volume voice command ("音量調到五") changes STREAM_MUSIC and the confirmation is spoken. 3/3 runs, zero `1009`/`1217`/`10022` in logcat — artifact: work/baoserver/P0/receipt.json

## P1. Real STT + free-form spoken answer (rules agent)

- [ ] 1.1 Build the STT registry (design §6) with providers `vertex_gemini` (through CMSAI), `sensevoice` and `canned`. No fallback; failure logs `stt_error` — artifact: baoserver/providers/stt/
- [ ] 1.2 Decode the h2asr uplink to PCM and feed the selected STT. Log `stt_ms`, `audio_ms` and `transcript_len`, never the text at info level — artifact: baoserver/edge/h2asr.py
- [ ] 1.3 Build the reply mapper: `speak_text` → `domain=chat`, `intent=chat_reply`, `answer.type T` (design §7). Commands map per design §5.1 — artifact: baoserver/core/mapper.py
- [ ] 1.4 Build the agent registry with provider `rules` (the RuleTable port) and an `echo` provider that speaks the transcript back — artifact: baoserver/agent/
- [ ] 1.5 Measure the latency of each STT provider on 20 recorded utterances (P50/P95, both providers) — artifact: work/baoserver/P1/stt-latency.json
- [ ] **P1 live acceptance**: with `agent=echo`, `stt=vertex_gemini`, the speaker repeats a free-form sentence ("今天天氣很好") back in Mandarin. Run 5 utterances, ≥ 4/5 spoken. Repeat with `stt=sensevoice`. Zero `10022`. This verifies D-5, the unregistered-intent `T` path — artifact: work/baoserver/P1/receipt.json

## P2. TTS providers + long answers

- [ ] 2.1 Build the TTS registry with `vertex_gemini` (transcoded to 16 kHz mono → Kratos Opus) and `sherpa_onnx`. No fallback; failure returns JSON `err_no` and logs `tts_error` — artifact: baoserver/providers/tts/
- [ ] 2.2 Multi-chunk h2tts per design §8: sentence split, state keyed by `sn`, `idx 1..N-1, -N`, `tts_chunk_late` at 8 s — artifact: baoserver/edge/h2tts.py
- [ ] 2.3 Unit vectors for multi-chunk (N=1, 2, 5), the GBK length cap and an empty `tex` — artifact: work/baoserver/P2/vectors-receipt.json
- [ ] **P2 live acceptance**: a rules reply of about 300 characters (5+ chunks) is spoken completely and in order with `tts=vertex_gemini`, then with `tts=sherpa_onnx`. Gap between chunks < 1 s by ear and in the log. Zero `1009`/`1011`. Record whether each chunk needs its own `44 00 00 00` header (resolves the design §8 UNVERIFIED) — artifact: work/baoserver/P2/receipt.json

## P3. Agent Phase 1: CMSAI "bao" webhook

- [ ] 3.1 G-CMSAI: the "bao" hook type, the binding command and the callback tool exist on the CMSAI side (dependency, open question Q-1) — artifact: none (external)
- [ ] 3.2 `cmsai_webhook` adapter: async POST plus `/agent/reply` callback, `turn_id` correlation, bearer token from secrets — artifact: baoserver/agent/cmsai_webhook.py
- [ ] 3.3 Deadline policy D-2: hold line at 4.5 s, a stored late answer, replay on 「剛剛呢」 — artifact: baoserver/core/conversation.py
- [ ] 3.4 Multi-turn context per design §9, plus one probe of `single_round_end_flag=0` (does the mic stay open?) — artifact: work/baoserver/P3/multiturn-probe.json
- [ ] **P3 live acceptance**: a question to the speaker reaches the bound CMSAI session, and its answer is spoken, either directly or through hold plus replay. A follow-up question refers to the previous turn ("那明天呢") and is answered in context. A voice command ("音量調到三") still changes the volume — artifact: work/baoserver/P3/receipt.json

## P4. Deploy on asuspve LXC + cutover

- [ ] 4.1 G-PVE: wuyangadmin approves the storage placement for the LXC rootfs and the model cache (TBD in design §10) — artifact: none (approval event)
- [ ] 4.2 LXC provisioning: Debian 12, user `baoserver`, venv at `/opt/baoserver`, models on the approved volume — artifact: deploy/lxc/README.md
- [ ] 4.3 systemd unit, logrotate and the health timer (design §13) — artifact: deploy/systemd/baoserver.service, deploy/logrotate/baoserver
- [ ] 4.4 Secrets placed on the LXC at runtime (`/etc/baoserver/secrets.env` 0600, GCP SA json 0600). `leak_guard.py` 0 hits over the repo — artifact: work/baoserver/P4/leak-guard.txt
- [ ] 4.5 G-NET cutover A: re-point the Windows portproxy connect address to the LXC IP:8120. Revert = re-point it to WSL — artifact: work/baoserver/P4/portproxy-show.txt
- [ ] **P4 live acceptance**: with WSL replica stopped, the speaker completes the P3 scenario through the LXC. Restart the service (`systemctl restart baoserver`) and reboot the LXC; the speaker works again within 60 s, with no device change. `/readyz` is green — artifact: work/baoserver/P4/receipt.json
- [ ] 4.6 (optional, G-DEV) cutover B: change the speaker hosts to the LXC IP with `r1-step2.sh`. This retires the Windows hop — artifact: work/device/<run>/result.json

## P5. Agent Phase 2: direct LLM with tools

- [ ] 5.1 `llm_direct` adapter: OpenAI-compatible and Vertex, the tool schema in design §5.3, one tool round, a 3.5 s budget — artifact: baoserver/agent/llm_direct.py
- [ ] 5.2 `get_weather` tool executed server-side (API key from secrets) — artifact: baoserver/agent/tools/weather.py
- [ ] 5.3 Latency report: P50/P95 end-of-speech → final result over 30 turns. P95 must be < 5.5 s — artifact: work/baoserver/P5/latency.json
- [ ] **P5 live acceptance**: free-form Q&A (5 questions) spoken without the hold line in ≥ 4/5. "把音量調大" through a tool call changes the volume. "明天台北天氣" speaks a real forecast. "藍牙打開" makes the speaker discoverable — artifact: work/baoserver/P5/receipt.json

## P6. Retire server/replica

- [ ] 6.1 Move `server/replica/` to `server/.history/replica/` (or tag it) once P4 has run for 7 days without `agent_deadline` > 20 % — artifact: none (git tag)
- [ ] 6.2 Update `docs/architecture.md` to baoserver — artifact: docs/architecture.md
