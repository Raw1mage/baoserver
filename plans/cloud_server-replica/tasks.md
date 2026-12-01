# Tasks: cloud_server-replica

> Every `- [x]` names a machine-verifiable artifact at the end of the same line (plan-builder tasks contract). Use `none (<reason>)` honestly.

## 1. Specification & Contract (Owner: ◆cloud_server-replica Spec Lead)

- [x] 1.1 Freeze protocol recovery (handshake, intent dispatch, six endpoints) with class:line evidence — artifact: work/replica/protocol-notes.md
- [x] 1.2 Freeze wire schemas for the six endpoints — artifact: work/replica/schemas/intent-protocol.response.json, work/replica/schemas/h2asr-result.json
- [!] 1.3 Emulator Qnet probe: capture the first h2asr session against a raw h2 listener on 8124 (no reply logic), decode framing per protocol-notes §5, record stream mapping and codec findings — artifact: work/replica/emu/qnet-probe/receipt.json
- [x] 1.4 Resolve the emulator triggers for the mute-key long press and an ASR session start (key source class, `input keyevent` or a test-only path) — artifact: work/replica/triggers.md
- [ ] 1.5 Recover the remaining unknowns that block M3: `IntentArguments.toJsonArray` layout, alarm/reminder slot schema, cold-boot intent names from a body-logging capture (keys only) — artifact: work/replica/protocol-notes.md

## 2. Implementation (Owner: ◆cloud_server-replica Worker)

- [x] 2.1 Allocate ports 8120–8127 via port_registry (project baobao, service replica-*) and record them — artifact: server/replica/ports.json
- [x] 2.2 A1 front door: TLS with our CA, host/port router, scrubbed JSONL logging — artifact: server/replica/front.py
- [x] 2.3 A2 stubs: passport :8888 token/user, speaker API (checkBindMijia, Wifi/getWifiInfo), OTA no-update incl. updateWakeupModel — artifact: server/replica/stubs.py
- [x] 2.4 A3 NLU core: `/intent/invoke` handler, business table, IntentProtocol builder, AgentHook + static RuleTable — artifact: server/replica/nlu.py, server/replica/agent_hook.py, server/replica/rules.json
- [x] 2.5 LAN media host on 8125 serving `work/replica/media/` under `/ainirobot/` (DD-6) — artifact: server/replica/main.py
- [x] 2.6 A4 h2asr stub on 8124: accept framed packets, ignore audio, return final result with `asr_content.resource` from AgentHook — artifact: server/replica/h2asr.py
- [x] 2.7 A4 h2tts stub on 8122 + SpeechBackend interface (silence/test tone backend) — artifact: server/replica/h2tts.py, server/replica/speech_backend.py
- [x] 2.8 Harness: `run-m1.sh` (emu-mitm.sh with jp-* → 127.0.0.1:812x mapping, AVD wipe, trigger, receipts) and `check_vectors.py` — artifact: scripts/replica/run-m1.sh, scripts/replica/check_vectors.py

## 3. Verification & Acceptance (Owner: ◆cloud_server-replica QA)

- [x] 3.1 All test vectors TV-1..TV-9 pass against the running replica — artifact: work/replica/emu/vectors-receipt.json
- [x] 3.2 M1-b in emulator: LAN audio fetched (mitm 200) and `:media` playback logged — artifact: work/replica/emu/M1-b/receipt.json
- [x] 3.3 M1-a in emulator: STREAM_MUSIC index equals the requested value after the ASR session — artifact: work/replica/emu/M1-a/receipt.json
- [x] 3.4 Leak guard over server/, scripts/replica/, work/replica/ and this package: 0 hits — artifact: work/replica/leak-guard.txt
- [ ] 3.5 Hand AgentHook contract to agent/voice-agent (handoff entry, interface doc) — artifact: plans/agent_voice-agent/proposal.md

## 4. Later milestones (Owner: ◆cloud_server-replica Worker; gated)

- [ ] 4.1 M2 real speech backends behind SpeechBackend (ASR needs codec from 1.3; TTS format from §6) — artifact: work/replica/emu/M2/receipt.json
- [ ] 4.2 M3 canned skills (weather.get_weather as answer.type T, served by RuleTable) — artifact: work/replica/emu/M3/receipt.json
- [ ] 4.3 G-DEV + G-NET (user approval events required): real-device CA, LAN DNS overrides, revert script — artifact: scripts/replica/revert-dns.md
