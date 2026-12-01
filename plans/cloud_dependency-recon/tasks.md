# Tasks: cloud_dependency-recon

> Every `- [x]` ends with an `artifact:` field on the same line, or `none (<reason>)`. Workers tick their own boxes.

## 0. Setup (Owner: ◆baobao Recon Analyst)

- [x] 0.1 Add `work/` to `.gitignore`; create `work/recon/secret/` with mode 0700 — artifact: .gitignore

## 1. Static Analysis — A1 (Owner: ◆baobao Recon Analyst)

- [x] 1.1 jadx export of the stock APK; extract URL, domain and IP literals, base-URL constants, and SDK init parameters (Tencent TXDevice / XiaoWei, Xiaomi push / MIoT, Baidu LBS, CMCM Orion/Kratos, OTA in `com.lanbao.update`) into `work/recon/static-endpoints.json` — artifact: scripts/recon/static-endpoints.sh
- [x] 1.2 Strings and symbol scan of the 50 `lib/arm/*.so` files for hosts, ports, URL paths and protocol markers — artifact: scripts/recon/static-endpoints.sh
- [x] 1.3 Pinning and TLS check: OkHttp `CertificatePinner`, custom `TrustManager`/`HostnameVerifier`, and native TLS use in `libssl`/`libcrypto` consumers — artifact: scripts/recon/static-endpoints.sh
- [x] 1.4 Offline extraction of the app `shared_prefs`/`databases` from `mmcblk0p11` (server config, device id, tokens) into `work/recon/secret/`; report keys only, in scrubbed form — artifact: scripts/recon/userdata-extract.sh
- [x] 1.5 Same static pass over the vendor helpers `com.lanbao.rk3229.service`, `com.lanbao.update` and `com.lanbao.bcdiag`, extracted from `mmcblk0p14` — artifact: scripts/recon/static-endpoints.sh

## 2. Passive Device Observation — A2 (Owner: ◆baobao Device Observer)

- [x] 2.1 Read-only socket snapshots mapped to packages at idle, every 10 s for 10 min — artifact: scripts/recon/device-netwatch.sh
- [x] 2.2 Filtered logcat of the speaker package, with tokens scrubbed — artifact: scripts/recon/device-netwatch.sh
- [ ] 2.3 Behaviour-trigger sessions with the user present: wake word, voice question, music request, button press, Bluetooth connect; each session gets timestamped capture — artifact: none (requires user presence; logs land in work/recon/passive/)
- [x] 2.4 Router DNS and connection log for the device IP over at least 24 h, supplied by the user — artifact: work/recon/router/flows.jsonl (sha256 4aa2489e11e56c18c0c8e172438890cb2625ee685d21de281429542fbbb44da5; 9238 flows, 2026-11-30T04:28:23+08:00..2026-12-01T04:28:21+08:00, 23.9994 h by flow timestamps; conntrack only per DD-8, no DNS log) merged by scripts/recon/build-map.sh into work/recon/dependency-map.json (sha256 0c34a56ad08ea74f8ad9566b1564c2c67ae6088d49dea6430572c8fbd4606c41; router cutoff 2026-12-01T04:28:21+08:00)

## 3. Emulator Dynamic Capture — A3 (Owner: ◆baobao Recon Analyst; depends on firmware/apk-mod-pipeline 1.1–1.3)

- [x] 3.1 mitmproxy on the host, AVD started with `-http-proxy`, user CA installed in the AVD — artifact: scripts/recon/emu-mitm.sh
- [ ] 3.2 Scenarios: cold boot, first-run binding, voice query (host audio routed to the emulator microphone), music request; flows saved per scenario — artifact: scripts/recon/emu-mitm.sh
- [x] 3.3 Flag endpoints that fail only under the proxy as `pinned` — artifact: scripts/recon/emu-mitm.sh

## 4. Classification — A4 (Owner: ◆baobao Recon Analyst)

- [x] 4.1 Merge all evidence into `work/recon/dependency-map.json` (schema `DependencyEntry`) — artifact: scripts/recon/build-map.sh
- [x] 4.2 Host-side liveness probe of each endpoint, one probe each, results stored in the map — artifact: scripts/recon/liveness-probe.sh

## 5. Report — A5 (Owner: ◆baobao Recon Analyst)

- [x] 5.1 Write `docs/cloud-dependency-map.md`: the boot→online→wake→ASR→NLU→TTS→playback chain, a per-dependency recommendation (replicate / stub / drop / bypass), and the redirect method for each — artifact: docs/cloud-dependency-map.md
- [x] 5.2 User review and acceptance of the report — artifact: none (user decision)
