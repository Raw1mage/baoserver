# Proposal: baoserver

## Why

- `server/replica/` proved the loop on the real speaker on 2026-12-01: wake, h2asr stream, canned ASR, `set_command`, volume change, then h2tts with Kratos Opus played audibly (`docs/architecture.md` §5). It is still a lab tool. It runs in WSL behind a Windows portproxy, it has a canned recognizer, it uses a static rule table, and it has no service supervision.
- baoserver is the fixed-deployment successor. It replaces the dead vendor bridge (`*.ainirobot.com`) permanently. The speaker talks to it, and it talks to an agent.

## User decisions (fixed, 2026-12-01, wo=B1-baoserver-plan)

1. **Two sides.**
   - Side A is the speaker, keeping the existing replica protocol surface: h2asr, h2tts, NLU resource JSON and the stubs.
   - Side B is an agent behind one internal contract. Input: `{device, session, transcript, context}`. Output: `{speak_text, commands[], end_session | continue}`.
2. **Agent adapters.**
   - `llm_direct` (lands FIRST, amended 2026-12-01/02): Vertex Gemini with a tool schema for device commands, routed via `cmsgw` External App Gateway (Wave 1A Mode A Vertex Relay — **LIVE** `wo=Q2-wave1a-live-baobao`, `POST http://<cmsgw-host>:1080/api/v2/ext/baoserver/model/generateContent`, `pinnedAccountId = "gemini-cli-subscription-raw-sob-com-tw--b0b"`, `project-79748e66-c07c-48d1-b0b` / `raw.example.com`, `autoRotate = false`) using Assume-Breach Ed25519 signing with a locally generated CT 510 keypair (`/etc/baoserver/cmsgw-ed25519.key`, `0640 root:baoserver`, zero private key sharing; only PEM SPKI public key registered with `opencode` `ext_admin`). GCP org policy `constraints/iam.disableServiceAccountKeyCreation` on `sobraw` blocks SA JSON key creation, so user ruled (2026-12-02) to consume `opencode`'s `gemini-cli` provider directly via `cmsgw` Mode A instead of bespoke SA key plumbing. OpenAI-compatible stays documented as secondary.
   - `cmsai_hook` (LAST, blocked on external delivery): unified **`cmsgw` External App Gateway** ("plugin hook ↔ agent session" binding in `opencode` `plans/gateway_external-agent-binding/`, superseding `plans/plugin-hook-binding/` / `BR_20261201_plugin_hook_session_binding`), not a bao-only hack; its ETA is after user review and behind their fleet P0.
   - The turn contract is frozen: inbound `{turn_id, device, session, transcript, context}` (`turn_id` required), reply `{speak_text, commands[], session}`. Every adapter is asynchronous (callback/poll); a deadline miss speaks the filler 「稍等」 and the answer is replayed on the next wake.
3. **STT and TTS are pluggable providers selected in config.**
   - First test: Gemini on Vertex, called via `cmsgw` Wave 1A Mode A Vertex Relay (**LIVE**, `project-79748e66-c07c-48d1-b0b` / `raw.example.com`, `pinnedAccountId = "gemini-cli-subscription-raw-sob-com-tw--b0b"`, `autoRotate = false`, LAN HTTP allowed only from `192.168.50.12/32`) using Assume-Breach Ed25519 per-request signing (`/etc/baoserver/cmsgw-ed25519.key`, `0640 root:baoserver`, private key never leaves CT 510). No GCP SA JSON key (`constraints/iam.disableServiceAccountKeyCreation`), no SSH tunnel backdoor on CT 510, and Google OAuth refresh tokens never leave the CMSAI host.
   - Local SenseVoice (STT) and sherpa-onnx (TTS) stay selectable.
   - **No automatic fallback and no automatic/silent GCP project switching (design D-4, D-13).** `cmsgw` Mode A fails closed on 429/401/quota errors (`autoRotate = false`, daily quota circuit breaker `429 EXT_QUOTA_EXCEEDED`); switching to backup GCP projects requires explicit verbal user authorization.
4. **Vertex TTS output is transcoded to the Kratos Opus contract** (`docs/reverse-engineering/h2tts-kratos-opus.md`).
5. **Deploy on CT 510 `baoserver` on asuspve** (resolved 2026-12-01): `192.168.50.12` (router fixed lease, DNS `baoserver`), 4 cores / 3 GiB, rootfs local-lvm 16G, mp0 local-lvm 10G at `/srv/baoserver`. Models >100 MB are staged via rawdb. The service runs non-root with `CAP_NET_BIND_SERVICE` and binds 443/80/8888/8003 directly. Secrets live in `/etc/baoserver`. exim4 is removed. G-PVE is done.
7. **Deadline (Q-2/Q-6): both.** The device pref `final_time_out` is raised to 12 000 ms (G-DEV, revertable; design §4.4), and the hold/filler line plus replay is kept for misses.
8. **Cutover (Q-4): B directly.** The speaker `/system/etc/hosts` is re-pointed to `192.168.50.12` (G-DEV, rollback to the current `.10` hosts). The Windows portproxy is the emergency rollback path only.
6. **Secrets are loaded at runtime from outside git.** This covers the `cmsgw` Mode A Ed25519 private key (`/etc/baoserver/cmsgw-ed25519.key`), webhook/callback tokens, and the weather API key.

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
- The final state is: a free-form Mandarin question asked to the speaker gets an agent answer spoken through the speaker, served from CT 510 under systemd, with no Windows hop (design D-9).

## Constraints

- The speaker's own timeout (design §4) bounds STT + agent to the `final_time_out` window: 6 s stock, 12 s after D-10 (agent budget ≈ 9 s). This is the main risk.
- Device writes happen only in tasks 3.5 (pref) and 4.5 (hosts), each under a recorded G-DEV approval.
- asuspve storage red line: nothing goes on `/` of the PVE host (`AGENTS.md` §2.5).
