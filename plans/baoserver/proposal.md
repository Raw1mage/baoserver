# Proposal: baoserver

## Why

- `server/replica/` proved the loop on the real speaker on 2026-12-01: wake, h2asr stream, canned ASR, `set_command`, volume change, then h2tts with Kratos Opus played audibly (`docs/architecture.md` §5). It is still a lab tool. It runs in WSL behind a Windows portproxy, it has a canned recognizer, it uses a static rule table, and it has no service supervision.
- baoserver is the fixed-deployment successor. It replaces the dead vendor bridge (`*.ainirobot.com`) permanently. The speaker talks to it, and it talks to an agent.

## User decisions (fixed, 2026-12-01, wo=B1-baoserver-plan)

1. **Two sides.**
   - Side A is the speaker, keeping the existing replica protocol surface: h2asr, h2tts, NLU resource JSON and the stubs.
   - Side B is an agent behind one internal contract. Input: `{device, session, transcript, context}`. Output: `{speak_text, commands[], end_session | continue}`.
2. **Agent adapters.**
   - Phase 1: HTTP POST to a CMSAI daemon webhook. On the CMSAI side, an agent session binds to the "bao" hook, the same way the LINE bot binds a group to a session.
   - Phase 2: a direct standard LLM API (OpenAI-compatible or Vertex), with a tool schema for device commands.
3. **STT and TTS are pluggable providers selected in config.**
   - First test: Gemini on Vertex through CMSAI.
   - Local SenseVoice (STT) and sherpa-onnx (TTS) stay selectable.
   - **No automatic fallback.** A provider failure is a logged error, and the device hears a fixed error line.
4. **Vertex TTS output is transcoded to the Kratos Opus contract** (`docs/reverse-engineering/h2tts-kratos-opus.md`).
5. **Deploy on a dedicated LXC on asuspve.** Storage placement is TBD until wuyangadmin approves it.
6. **Secrets are loaded at runtime from outside git.** This covers GCP credentials, webhook tokens and the weather API key.

## Original requirement wording (baseline)

- 「baoserver 取代官方橋接：A 端是小豹，B 端是 agent」 (paraphrase of the work order; the user's verbatim words were not supplied to this worker).

## Scope

### IN
- Repackaging `server/replica` as the `baoserver` service: config, provider registry, agent adapters, health endpoint, systemd unit, log rotation.
- A real STT step in the h2asr path (Opus uplink → PCM → provider → transcript).
- Free-form spoken answers (`answer.type T`) and long answers through multi-chunk h2tts.
- Conversation state on the server for multi-turn use.
- LXC deployment and a network cutover with a revert.

### OUT
- Device-side changes beyond what already exists (hosts and CA). The cutover option chosen needs none.
- Captive-portal Wi-Fi provisioning (deferred, `docs/architecture.md` §7).
- A replacement wake word, on-device inference, and APK patches on the real device.
- Music catalogues. LAN media stays as it is today.

## Non-goals

- Verifying the vendor signs (DD-3 of cloud_server-replica stays in force).
- Automatic provider failover.

## Success

- Phase acceptance tests in `tasks.md` pass live on the real speaker.
- The final state is: a free-form Mandarin question asked to the speaker gets an agent answer spoken through the speaker, served from the LXC under systemd, with the Windows host relaying only TCP (or not at all, see design D-9).

## Constraints

- The speaker's own timeouts (design §4) bound the whole STT + agent budget to about **6 s** after the end of speech on a cold device. This is the main risk.
- Read-only on the device during this plan, unless a later phase records a G-DEV approval.
- asuspve storage red line: nothing goes on `/` of the PVE host (`AGENTS.md` §2.5).
