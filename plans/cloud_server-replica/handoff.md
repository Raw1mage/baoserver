# Handoff: cloud_server-replica

## Execution Contract

- Deliver `server/replica/` (modules per `idef0.json`) and `scripts/replica/` so that, in the emulator (firmware DD-1 option B, build emu0002), the stock app (a) changes STREAM_MUSIC volume from a replica h2asr result and (b) plays a LAN-hosted audio file from a replica `/intent/invoke` answer.
- Done = tasks 1.x–3.x ticked with artifacts, every test vector passes `scripts/replica/check_vectors.py`, M1-a and M1-b receipts `outcome: ok`, leak guard 0 hits.
- Wire shapes come only from `work/replica/schemas/`; a live mismatch updates the schema and `protocol-notes.md` first (record an event).

## Required Reads

- `work/replica/protocol-notes.md` (all sections; §2.5 decides M1 paths).
- `work/replica/schemas/*.json`.
- `docs/cloud-dependency-map.md` (§4 scope column, §5 unknowns).
- `plans/cloud_server-replica/design.md` (DD-1..DD-8), `spec.md`, `errors.md`.
- `plans/firmware_apk-mod-pipeline/design.md` DD-1, DD-11..DD-13 (emulator baseline, emu-only patches).
- `scripts/recon/emu-mitm.sh` (harness, CA install hook, DNS-override mode).

## Stop Gates In Force

- G-DEV: anything on the real speaker (adb, CA install, hosts, APK) needs explicit user approval recorded as an event.
- G-NET: router DNS or any router change needs explicit user approval; warroom is never touched.
- Port binding only after the port_registry allocation in task 2.1 (DD-4).
- Never verify or store vendor secrets; never replay or craft calls to vendor hosts.
- No /tmp, no sudo, no commit, no `.state.json` edits by workers.
- If task 1.3 shows the Qnet stream undecodable, stop M1-a and send `[BRNS-ASK]` with the fallback options (design Risks).

## Execution-Ready Checklist

- [ ] Plan promoted to `implementing` by the duty officer.
- [ ] AVD with emu0002 boots (firmware 1.3 receipt) and `emu-mitm.sh --capture A` still runs.
- [ ] mitmproxy venv at `$HOME/.local/opt/mitmproxy-venv` has `h2` (DD-1).
- [ ] Port range 8120–8127 still free in port_registry.
- [ ] A test audio file chosen and placed under `work/replica/media/` (not a secret, licence-free).
