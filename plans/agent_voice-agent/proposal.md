# Proposal: agent_voice-agent

## Why

- Main line step 3: once BAOBAO talks to our replica (`cloud/server-replica`), the speaker becomes a voice front end for our own services. The target is a voice-driven agent that can be asked to do anything: answer, control home devices, run tools, report.
- The device itself is too weak for heavy speech or LLM work (490 MiB RAM, ARMv7), so the intelligence runs on a LAN host and the speaker only captures, wakes and plays.

## Original Requirement Wording (Baseline)

- 「打造我們自己的客製化服務，包含語音驅動agent做任何事」

## Requirement Revision History

- 2026-11-30: created in `proposed` state as a placeholder for main line step 3. Design is blocked on `cloud/server-replica` exposing the agent-hook API.

## Effective Requirement Description

1. Receive the user utterance from the replica's agent-hook (audio or recognised text) and return the reply (text plus audio) for playback on BAOBAO.
2. Route intents to tools or agents running on the LAN (home automation, information, custom skills).
3. Keep speech recognition, LLM and TTS off the device.

## Scope

### IN
- Agent runtime, ASR/TTS selection, tool routing, conversation state — all on a LAN host.

### OUT
- Device-side wake-word replacement and audio capture changes (only if the replica path cannot supply them; decided after recon).
- Captive-portal Wi-Fi provisioning (deferred).

## Non-Goals

- On-device LLM inference.

## Constraints

- Depends on the agent-hook contract defined in `cloud/server-replica`.
- End-to-end latency target and supported languages to be set in design (Mandarin / Taiwanese Mandarin first).

## What Changes

- New `agent/` service tree on the LAN host.

## Capabilities

### New Capabilities
- voice-agent: spoken request in, spoken answer and actions out, through BAOBAO.

### Modified Capabilities
- BAOBAO speaker: replies come from our agent instead of the vendor assistant.

## Impact

- Consumes `cloud/server-replica` agent-hook; may request patches through `firmware/apk-mod-pipeline`.
