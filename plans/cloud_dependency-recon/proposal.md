# Proposal: cloud_dependency-recon

## Why

- BAOBAO's stock app (`com.cmcm.xiaobao.speaker.taiwan`) depends on vendor cloud services. Some of them may already be dead, and the remaining ones can disappear at any time. The project's main line is to (1) find out exactly how the speaker depends on those servers, (2) replicate a server that the speaker can connect to, and (3) build our own services on top, including a voice-driven agent.
- Steps 2 and 3 cannot be designed until step 1 produces evidence: which endpoints, which protocols, which auth, which function each serves, whether pinning or proprietary SDK protocols block impersonation.

## Original Requirement Wording (Baseline)

- 「目前第一件重要的事還是集中在「找出它怎麼倚賴原server運作的」然後「復刻一個server讓它連接」從而「打造我們自己的客製化服務，包含語音驅動agent做任何事」」
- 「有機會改的話希望能改成開機建立capitcal wifi server讓手機可以登入一個mini server來設置系統wifi登入。這可能會是將來我們對裝置掌控度比較高之後才考慮的事。」

## Requirement Revision History

- 2026-11-30: created as the first plan of the main line (recon → replica → custom services). Captive-portal Wi-Fi provisioning recorded as deferred.

## Effective Requirement Description

1. Enumerate every network dependency of the stock app and its vendor helpers: domain/IP, port, protocol, TLS and pinning, auth material, owning component/process.
2. Map each dependency to the speaker function it serves (boot/online state, binding, wake, ASR, NLU, TTS, music/content, IoT, push, OTA, telemetry).
3. Measure liveness of each endpoint today (alive / dead / changed).
4. Classify replicability and the redirect method each would need (DNS override, trusted CA, APK patch, infeasible).
5. Deliver a dependency map (`work/recon/dependency-map.json`) and a report (`docs/cloud-dependency-map.md`) that becomes the control input of `cloud/server-replica`.

## Scope

### IN
- Static analysis of the backed-up APK, its 50 `lib/arm` native libraries, and offline app data from the `userdata` image.
- Read-only observation of the live device (sockets, owning processes, logcat, properties).
- Router-side DNS/connection logs supplied by the user.
- Dynamic capture of the APK in the emulator with a TLS-intercepting proxy (reuses `firmware/apk-mod-pipeline` A1).
- Host-side liveness probes of discovered endpoints.

### OUT
- Building the replica server (`cloud/server-replica`).
- Any write to the device (user CA install, hosts file, DNS settings) — later plans, behind approval.
- Captive-portal Wi-Fi provisioning (deferred until device control is higher).

## Non-Goals

- Attacking or load-testing vendor infrastructure; probes are single, low-rate connections.
- Publishing extracted keys, tokens or device identifiers.

## Constraints

- Device stays read-only (same policy as the inspection pass).
- Credential-bearing material (tokens, keys, Wi-Fi config, device secrets) stays under untracked `work/recon/secret/` (mode 0700); reports reference it in scrubbed form only.
- Scratch under `$XDG_CACHE_HOME/scratch/baobao-*`.
- Behaviour-trigger sessions (speaking to the speaker, pressing buttons) need the user physically present.

## What Changes

- New `scripts/recon/` analysis scripts, `work/recon/` evidence corpus (untracked), `docs/cloud-dependency-map.md` report.

## Capabilities

### New Capabilities
- dependency-map: machine-readable inventory of every cloud dependency with function, liveness and replicability.
- evidence-corpus: reproducible static, passive and dynamic evidence behind each map entry.

### Modified Capabilities
- none (read-only analysis)

## Impact

- Feeds `cloud/server-replica` (control input) and `firmware/apk-mod-pipeline` task 2.5 (which patch to make first).
