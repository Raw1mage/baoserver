# Proposal: firmware_apk-mod-pipeline

## Why

- The stock `xiaobaoTWSpeaker.apk` (`com.cmcm.xiaobao.speaker.taiwan`) is the dominant RAM consumer (about 185 MiB PSS over 4 processes on a 490 MiB device) and keeps talking to cloud services (Tencent TXDevice/AV, Xiaomi push/MIoT, Baidu location) whose health is unknown.
- Any change to the stock app on the only physical unit risks losing the speaker functions (audio, buttons, Bluetooth) or, in the worst case, the only management path (Wi-Fi ADB; no external USB port).
- A repeatable pipeline is needed: reproduce the APK in an emulator, modify it there, prove it, and only then write it back to BAOBAO with an automatic way back.

## Original Requirement Wording (Baseline)

- 「需要一個android simulator環境來復現這個apk的運作，然後拆解apk，修改apk，在模擬環境測試成功後，再改寫回baobao。當然也可以嘗試寫一些failover腳本讓修改失敗的時候會自動還原本來的apk（如果存儲空間允）」
- 「很好。請用plan-builder把整個計畫固化。」

## Requirement Revision History

- 2026-11-30: initial draft created via plan-init.ts and filled from the session plan (emulator verification + device failover).
- 2026-11-30: repositioned as an enabling plan. The main line is `cloud/dependency-recon` → `cloud/server-replica` → `agent/voice-agent`. Here, A1 (emulator) serves the recon's dynamic capture, and the first functional patch (task 2.5) is chosen from the recon report, typically an endpoint redirect or unpinning. Captive-portal Wi-Fi provisioning is recorded as deferred, until device control is higher.

## Effective Requirement Description

1. Provide an emulator environment that matches the device platform (ARMv7, Android 5.1.1 / API 22) closely enough to launch the stock APK and observe its behaviour.
2. Decompile the stock APK into an editable, rebuildable source tree and map its components.
3. Apply modifications as reviewable patches and rebuild a signed APK.
4. Prove each modified APK in the emulator against a regression checklist before it may touch the device.
5. Deploy to BAOBAO only through a failover script that keeps the original APK and restores it automatically when post-deploy health checks fail, provided storage allows.

## Scope

### IN
- Host tooling: Android SDK emulator, apktool, jadx, zipalign/apksigner, under WSL.
- Emulator image and the stub layer needed for Rockchip/vendor dependencies.
- Decompile, patch, rebuild, sign for `xiaobaoTWSpeaker.apk` and its `lib/arm` native libraries.
- Emulator regression suite and device health check.
- Deploy, failover and rollback scripts for `/system/app/xiaobaoTWSpeaker/`.

### OUT
- Boot image, kernel, bootloader, recovery or partition-table changes (separate plan, separate approval).
- Wi-Fi / adbd configuration changes.
- Writing new replacement apps (media endpoint, MQTT bridge, voice satellite) — follow-up plans.
- Captive-portal Wi-Fi provisioning (a boot-time AP plus a mini web server replacing the vendor Bluetooth/app binding) — deferred until device control is higher.

## Non-Goals

- Full hardware emulation of the RK3229 board (codec, keypad, LEDs).
- Bypassing vendor cloud accounts or licence checks of third parties.

## Constraints

- Every device write needs explicit user approval at the deploy gate.
- The full partition backup in `backups/partitions/` (16 partitions, sha256 in `backups/sha256sums.txt`) is the last-resort restore source and must stay intact.
- `/system` is ext4 `ro` without dm-verity (`backups/config/fstab.rk30board`); a remount needs root, which is not yet proven.
- Free space at inspection: `/system` about 445 MiB, `/data` about 724 MiB; stock APK 36 MiB plus 35 MiB native libs.
- Secrets in `backups/config/wpa_supplicant_*.conf` never enter git or logs.
- Scratch lives under `$XDG_CACHE_HOME/scratch/baobao-*`, never `/tmp`.

## What Changes

- New `scripts/emu/`, `scripts/apk/`, `scripts/device/` tool scripts.
- New `work/apk/` decompiled tree and `patches/` patch series (git-tracked patches, untracked build outputs).
- The device `/system/app/xiaobaoTWSpeaker/` content changes only through the deploy script.

## Capabilities

### New Capabilities
- emulator-repro: boot an API 22 armeabi-v7a emulator and run the stock APK with vendor stubs.
- apk-workbench: decompile, patch, rebuild, sign, diff.
- emu-regression: scripted checks with a pass/fail receipt.
- device-failover-deploy: guarded swap with automatic restore of the original APK.

### Modified Capabilities
- BAOBAO speaker app: behaviour changes defined per patch; default behaviour preserved unless a patch says otherwise.

## Impact

- Device: `/system/app/xiaobaoTWSpeaker/`, `/data/dalvik-cache`, `/data/data/com.cmcm.xiaobao.speaker.taiwan`, a new `/data/local/baobao-failover/` store.
- Host: about 10 GiB for SDK and emulator images.
- Docs: `README.md` and `docs/` gain the pipeline usage once verified.
