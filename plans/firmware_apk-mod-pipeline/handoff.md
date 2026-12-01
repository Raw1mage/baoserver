# Handoff: firmware_apk-mod-pipeline

## Execution Contract

- Deliver the scripts and artifacts named in `tasks.md`. Each task is done when its artifact exists, runs, and leaves a receipt or report under `work/receipts/`.
- Workers tick their own `tasks.md` boxes with the `artifact:` field. The coordinator never ticks a box.
- Done for the whole plan means every item in the `spec.md` Acceptance Checks list is satisfied with evidence. The forced-failure drill (5.5) is part of done.

## Required Reads

- `plans/firmware_apk-mod-pipeline/spec.md`, `design.md` (DD-1..DD-8), `errors.md`, `data-schema.json`.
- `docs/system-recon-and-dev-analysis.md` — device facts, risks, read-only policy.
- `backups/config/fstab.rk30board`, `backups/sha256sums.txt`.

## Stop Gates In Force

- G1: any device write (remount, push to `/system`, `pm install`, file under `/data/local/`) — explicit user approval per run.
- G2: `adb root` (restarts adbd) — explicit user approval.
- G3: patch scope for task 2.5 — user decides what the first functional modification is.
- G4: deploy path A vs B — user confirms the preflight recommendation.
- G5: forced-failure drill (5.5) and first real deploy (5.6) — explicit user approval.
- Stop and report on `EMU_ARM32_UNAVAILABLE`, `DEPLOY_NO_PATH`, or any sha256 mismatch against `backups/sha256sums.txt`.

## Execution-Ready Checklist

- [ ] `/dev/kvm` accessible to the user and at least 20 GiB free on the host volume.
- [ ] `backups/sha256sums.txt` verifies cleanly (`sha256sum -c`).
- [ ] Device reachable at `192.168.50.64:9876` for A4 and A5 only.
- [ ] `work/` and SDK paths are listed in `.gitignore`. No secret from `backups/config/wpa_supplicant_*.conf` is in git.
