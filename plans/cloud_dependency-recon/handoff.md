# Handoff: cloud_dependency-recon

## Execution Contract

- Deliver `work/recon/dependency-map.json` and `docs/cloud-dependency-map.md`. Every core-function entry (boot, online, wake, ASR, NLU, TTS, playback) must be `confirmed` (2 or more sources), or explicitly marked `suspected` with the missing source named.
- Workers tick their own tasks with artifacts.

## Required Reads

- `plans/cloud_dependency-recon/design.md` (DD-1..DD-7), `data-schema.json`, `errors.md`.
- `docs/system-recon-and-dev-analysis.md` — inspection facts and the read-only policy.
- `plans/firmware_apk-mod-pipeline/design.md` DD-1, DD-2 — the emulator constraints that A3 reuses.

## Stop Gates In Force

- No device write of any kind. `adb root` needs explicit user approval.
- Secrets never leave `work/recon/secret/`. Nothing from that directory goes into git, reports or chat.
- Tasks 2.3 and 2.4 wait for the user (physical presence, router access).
- Liveness probes: one probe per endpoint. Never a scan or a load test.

## Execution-Ready Checklist

- [ ] `.gitignore` covers `work/`.
- [ ] `backups/sha256sums.txt` verifies for the APK and the userdata and system images.
- [ ] jadx, apktool and debugfs (e2fsprogs) are available on the host without sudo, or a user-space install path is chosen.
