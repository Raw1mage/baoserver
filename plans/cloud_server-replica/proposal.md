# Proposal: cloud_server-replica

## Why

- Main line step 2: once `cloud/dependency-recon` shows how BAOBAO depends on the vendor cloud, run our own LAN server that the speaker connects to instead. The speaker should keep working, or work again, without the vendor, and we should own the protocol surface.
- The replica is also the attachment point for step 3: custom services, including a voice-driven agent.

## Original Requirement Wording (Baseline)

- 「目前第一件重要的事還是集中在「找出它怎麼倚賴原server運作的」然後「復刻一個server讓它連接」從而「打造我們自己的客製化服務，包含語音驅動agent做任何事」」

## Requirement Revision History

- 2026-11-30: created in `proposed` state. Design is blocked on the accepted report of `cloud/dependency-recon`.
- 2026-11-30: recon 5.2 accepted; design unblocked. User defines the product core: (1) voice command → play music or sound; (2) device control (volume, Bluetooth on/off/pairing); (3) canned skills such as weather, answered with speech. The replica succeeds when it returns NLU responses that the stock app executes locally. Handshake recovery comes first (amend 2026-11-30).

## Effective Requirement Description

1. Implement LAN-hosted replicas for the 6 dependencies the recon report marks `replicate` or `stub`: jp-ovs `/intent/invoke`, jp-passport (incl. `:8888`), jp-xiaobaoapispeaker, jp-h2asr, jp-h2tts, OTA `/check/*`. Everything else follows the report's drop/bypass column.
1a. Milestone 1 (emulator): replica NLU makes the stock app (a) execute a volume-change intent and (b) play a LAN-hosted audio file.
2. Redirect the speaker to the replicas with the least invasive method per entry: DNS override, then DNS plus our CA, then an APK patch through `firmware/apk-mod-pipeline`.
3. Expose a stable internal API at the replica (audio in, text or intent out, audio out) that `agent/voice-agent` plugs into.
4. Keep a one-step revert to vendor endpoints.

## Scope

### IN
- Replica service(s) on a LAN host, plus the DNS/CA redirect setup.
- Protocol emulation for the `easy` and `medium` entries; bypass designs for `hard` entries.

### OUT
- Voice agent logic (`agent/voice-agent`).
- Captive-portal Wi-Fi provisioning. It is deferred until device control is higher (boot-time AP plus a mini web server replacing the vendor Bluetooth/app binding).

## Non-Goals

- Re-implementing vendor-secret-dependent services marked `infeasible`; those are bypassed or dropped.

## Constraints

- Design cannot start before the recon report is accepted (recon task 5.2).
- Device-side redirects (hosts file, user CA, DNS setting, APK patch) go through the apk-mod-pipeline deploy gates and need user approval.
- Replica host runs on the LAN; ports come from the port registry.

## What Changes

- New `server/` replica service tree; redirect configuration; possibly APK patches in `patches/`.

## Capabilities

### New Capabilities
- cloud-replica: LAN services that answer the speaker's cloud calls.
- agent-hook: internal API for audio/intent hand-off to custom services.

### Modified Capabilities
- BAOBAO speaker: talks to the LAN replica instead of the vendor cloud for redirected dependencies.

## Impact

- Depends on `cloud/dependency-recon` (control) and `firmware/apk-mod-pipeline` (redirect via patch, deploy gates).
- Feeds `agent/voice-agent`.
