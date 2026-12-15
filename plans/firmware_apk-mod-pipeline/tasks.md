# Tasks: firmware_apk-mod-pipeline

> Every `- [x]` must end with an `artifact:` field on the same line naming a machine-verifiable file, or `none (<reason>)`. Ticks happen at the execution site (worker), never by the coordinator afterwards.

## 1. Emulator Environment — A1 (Owner: ◆baobao Env Engineer)

- [x] 1.1 Install pinned SDK cmdline-tools, emulator and `system-images;android-22;default;armeabi-v7a` under `$HOME/Android/Sdk`; probe ARM32 guest boot and record the DD-1 choice — artifact: scripts/emu/setup-sdk.sh
- [x] 1.2 Extract `/system/app`, `/system/priv-app`, `/system/framework`, `/system/lib`, `/system/etc` from `backups/partitions/mmcblk0p14` with userspace ext4 tools into `$XDG_CACHE_HOME/scratch/baobao-system/` (no sudo, no loop mount) — artifact: scripts/emu/extract-system.sh
- [x] 1.3 Create and boot the AVD, push vendor packages (`com.lanbao.*`) and needed libs, add stubs only for services the stock app crashes without — artifact: scripts/emu/create-avd.sh

## 2. APK Workbench — A2 (Owner: ◆baobao APK Engineer)

- [x] 2.1 Verify the pristine APK sha256 against `backups/sha256sums.txt`; apktool decode to `work/apk/src`, jadx export to `work/apk/jadx`; write a component map (activities, services, receivers, processes, native libs) — artifact: scripts/apk/decompile.sh
- [x] 2.2 Record the stock signer certificate digest and compare it with the AOSP public test key (`platform` / `testkey`) — input to DD-4 — artifact: scripts/apk/decompile.sh
- [x] 2.3 Build pipeline: apply `patches/NNNN-*.patch`, apktool build, zipalign, apksigner, write the build manifest JSON (sha256, patch list, signer) — artifact: scripts/apk/build.sh
- [x] 2.4 No-op round trip: rebuild with zero patches and prove the same sha256 on 2 consecutive builds — artifact: scripts/apk/build.sh
- [ ] 2.5 First functional patch, chosen from the accepted `cloud/dependency-recon` report (for example redirecting an endpoint to the LAN replica, or removing pinning), and confirmed by the user — artifact: none (patch scope pending recon report and user decision)

## 3. Emulator Regression — A3 (Owner: ◆baobao QA Engineer)

- [x] 3.1 Regression runner: install, launch, collect processes, crash/ANR logcat, `dlopen` results for `lib/arm`, write the receipt JSON — artifact: scripts/emu/regression.sh
- [x] 3.2 Stock baseline receipt (`--baseline`) on the pristine APK — artifact: work/emu/regression-baseline-20261215T103152Z/receipt.json
- [x] 3.3 Candidate regression for the no-op build and for each patch; the verdict compares against the baseline — artifact: work/emu/regression-candidate-20261215T103710Z/receipt.json

## 4. Device Preflight — A4 (Owner: ◆baobao Device Engineer)

- [x] 4.1 Read-only preflight: on-device APK sha256 equals the backup, signer from `pm`/`dumpsys package`, `/data` and `/system` free space, `ro.debuggable`, `su` presence, without `adb root` — artifact: scripts/device/preflight.sh
- [x] 4.2 Unpack `backups/partitions/mmcblk0p7` (boot) offline and locate a usable boot hook (`flash_recovery`/`install-recovery.sh` or similar) in `init*.rc` for Path B — artifact: scripts/device/preflight.sh
- [ ] 4.3 `adb root` probe — ONLY after explicit user approval, because it restarts adbd — artifact: none (gated by user approval)

## 5. Guarded Deploy & Failover — A5 (Owner: ◆baobao Device Engineer)

- [x] 5.1 Health check per DD-6 (processes, `wlan0` IPv4, ADB answer, no crash loop, audio probe) writing the `healthy` marker — artifact: scripts/device/health-check.sh
- [x] 5.2 Rollback: restore the original APK, libs and app data from `/data/local/baobao-failover/orig/`, verify the sha256 — artifact: scripts/device/rollback.sh
- [ ] 5.3 Path A guard APK `baobao-guard` (boot counter, health deadline, uninstall of the update) — artifact: guard/baobao-guard/
- [x] 5.4 Deploy script: receipt gate, storage gate, stage original, deploy through the chosen path, arm failover — artifact: scripts/device/failover-deploy.sh
- [ ] 5.5 Forced-failure drill on the device with the no-op build plus an injected crash; prove the automatic restore — ONLY after user approval — artifact: none (gated by user approval)
- [ ] 5.6 Deploy the first functional candidate after user approval; 2 healthy boots — artifact: none (gated by user approval)

## 6. Documentation

- [ ] 6.1 Update `README.md` and `docs/` with pipeline usage once verified — artifact: README.md
