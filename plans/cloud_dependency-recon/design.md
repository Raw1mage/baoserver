# Design: cloud_dependency-recon

## Context

- Manifest evidence already in hand: Tencent TXDevice/AV (`com.tencent.device.TXDeviceCoreService`, `com.tencent.av.service.AVService` in `:audio`), Tencent XiaoWei speech (`com.cm.speech.xiaowei.TencentXiaoWeiService` in `:asr`), CM speech ASR upload (`com.cm.speech.asr.UploadService`), Xiaomi push (`XMPushService`) and MIoT host (`MiotHostService`), Baidu location (`com.baidu.lbsapi.API_KEY`), CMCM Orion/Kratos log upload in `:other`, `com.xiaobao.silent.reboot` action.
- Native libs that likely carry protocols: `libtxdevicesdk.so`, `libtencentECC.so`, `libqnet-arm.so`, `libNetworkAPI.so`, `libclient.so`, `libmiio.so`, `libmsmart.so`, `libxplatform.so`, `libwxvoiceembed.so`, `libWXVoice.so`.
- Live sockets seen at inspection: HTTP, HTTPS, TCP 5222 (XMPP, likely Xiaomi push), TCP 8088, some `CLOSE_WAIT`/`SYN_SENT` (possible dead endpoints). Owners were not proven.
- Offline sources: `backups/apks/`, `backups/partitions/mmcblk0p11` (userdata, app `shared_prefs`/`databases`), `mmcblk0p14` (system).

## Goals / Non-Goals

**Goals**

- One evidence-backed entry per dependency, covering function, liveness, replicability and redirect method.
- An end-to-end function chain: boot → online → wake → ASR → NLU → TTS → playback, with each hop named.

**Non-Goals**

- Building or deploying anything to the device.

## Architecture

IDEF0 (`idef0.json`): A1 Static Analysis → A2 Passive Device Observation → A3 Emulator Dynamic Capture → A4 Dependency Classification → A5 Replication Feasibility Report. A1–A3 are independent evidence sources; A4 merges them; A5 turns the map into replica requirements.

## Decisions

- DD-1: Three independent evidence sources are triangulated. An entry needs at least 2 sources (static + passive or static + dynamic) to be `confirmed`; a single source gives `suspected`.
- DD-2: Passive device observation is read-only. Sockets come from `/proc/net/tcp{,6}`/`udp{,6}`, mapped to packages through socket inode → `/proc/<pid>/fd` where readable, else uid → `dumpsys package`. No `adb root` unless approved separately.
- DD-3: Dynamic TLS capture runs in the emulator. Android 5.1 apps trust user-installed CAs by default (the network-security-config opt-out exists only from API 24). Endpoints that still fail under the proxy are classified `pinned` and need an APK patch.
- DD-4: Router-side DNS logs are the authoritative domain list for the real device. The user supplies them, because the agent has no router access.
- DD-5: Offline app data is extracted from the userdata image with userspace ext4 tools (`debugfs`), no sudo and no loop mount. If `/data` turns out encrypted (fstab is `encryptable`), the task reports `not-run`.
- DD-6: Liveness is probed from the host only: DNS resolve, TCP connect, TLS handshake, one HTTP request at most per endpoint. Vendor services are never stressed.
- DD-7: The replicability classes are `easy` (plain HTTP or TLS without pinning; DNS plus our CA suffices), `medium` (pinning or hard-coded IP; needs an APK patch), `hard` (proprietary binary or encrypted protocol inside a native SDK, e.g. TXDevice ECC) and `infeasible` (requires vendor-held secrets on the server side). Hard and infeasible entries also get a bypass option (patch out or replace the client module).
- **DD-8**: Task 2.3 (user-present trigger sessions) is dropped and the router capture for 2.4 is reduced to the zero-change conntrack poller only. Reason: the user reports the vendor cloud backend no longer exists and every wake returns a network-unavailable answer; passive capture already shows 203.0.113.112:443 never answers. Endpoints that the app only contacts after a successful backend session (ASR, TTS, passport, wake upload) will be characterised from static analysis plus emulator capture (A3) against a stub server instead of from live traffic. dnsmasq query logging and router tcpdump approvals were withdrawn on 2026-11-30.
- **DD-9**: User ruled on 2026-11-30: main-process endpoints are characterised from static and passive evidence; there is no separate :other-only capture. Region selection is fixed at build time: release hard-wires jp-* and kratosConfig.ini is overwritten from the APK asset on every init (work/recon/region-selection.md). Task 3.1 runs only once the emulator-only Bluetooth null-guard build starts. Its scope is one stock-host cold boot plus one emulator-only DNS override of jp-* to the live non-jp IPs, which tests whether the CN backend accepts this device's tenant.
- **DD-10**: User ruled on 2026-11-30: the live non-jp CN production backend counts as unusable for the stock client. In emulator capture B, with jp-* overridden to the CN IPs, there was no HTTP response within the app's ~10 s okhttp timeout (14/14 /intent/invoke, 1/1 checkBindMijia). The DNS-redirect-to-CN route is dropped, and no timeout-extension patch will be built. The core chain (jp-ovs intent, passport, speaker API, h2asr/h2tts) must therefore come from the cloud/server-replica plan.

## Risks / Trade-offs

- The emulator may not run ARM32 (apk-mod-pipeline DD-1). Mitigation: A3 becomes `not-run`, and DD-1 confidence then rests on static plus passive evidence.
- Tencent and Xiaomi SDKs use encrypted proprietary channels that cannot be read. Mitigation: record endpoint, timing and size patterns, and classify as `hard` with a bypass option.
- Extracted data contains secrets. Mitigation: untracked `work/recon/secret/`, scrubbed reports, `.gitignore` entry before the first extraction.

## Critical Files

- `backups/apks/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk` and `lib/arm/` — static analysis input.
- `backups/partitions/mmcblk0p11` — userdata image (app config and tokens).
- `work/recon/dependency-map.json` — the deliverable data (schema in `data-schema.json`).
- `docs/cloud-dependency-map.md` — the deliverable report.
