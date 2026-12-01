# Design: firmware_apk-mod-pipeline

## Context

- Device: RK3229, ARMv7, Android 5.1.1 (API 22) `userdebug` / `test-keys`, SELinux permissive, Wi-Fi ADB `192.168.50.64:9876` as `shell` (root unproven). No external USB port.
- Target: `/system/app/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk` (36 MiB) + `lib/arm/*.so` (50 libs, about 35 MiB), package `com.cmcm.xiaobao.speaker.taiwan`.
- Manifest facts (decoded from the backup): `BootStartReceiver` on `BOOT_COMPLETED`; processes `:audio` (Tencent AV), `:media` (ORMediaService), `:asr` (speech), `:state` (RunningStateStatService, watchdog candidate), `:other` (log upload); cloud SDKs Tencent TXDevice, Xiaomi push / MIoT, Baidu location; Wi-Fi change permissions.
- `/system` is ext4 `ro` with no dm-verity (`fstab.rk30board`). `/data` has about 724 MiB free.
- Full 16-partition backup plus APK, libs and config exist under `backups/` with 76 sha256 lines in `backups/sha256sums.txt`.
- Host: WSL, OpenJDK 21, `/dev/kvm` present, no Android SDK yet, Windows `adb.exe` 37.0.1.

## Goals / Non-Goals

**Goals**

- Reproduce the stock APK in an emulator well enough to exercise its Java layer and native-library loading.
- Turn the APK into a patchable, rebuildable tree with patches as the reviewable unit.
- Gate every device write behind an emulator receipt and a user approval.
- Restore the original APK automatically when a deployed build fails health checks.

**Non-Goals**

- Emulating codec, keypad, LEDs or Rockchip vendor services faithfully; they are stubbed.
- Boot image, kernel, recovery, bootloader, Wi-Fi or adbd changes.

## Architecture

IDEF0 (`idef0.json`) is the skeleton and code map:

- A1 Emulator Environment — SDK, emulator, AVD and vendor stub layer.
- A2 APK Workbench — decompile, patch, rebuild, sign.
- A3 Emulator Regression — install into the AVD, run checks, emit a receipt.
- A4 Device Preflight — read-only proof of signer path, root path, storage and boot hook.
- A5 Guarded Deploy & Failover — stage original, swap, health check, auto-restore.

GRAFCET (`grafcet.json`) runs A1 → A2 → A3 → A4 → user approval → A5. A3 failure returns to A2. A5 health failure triggers restore and returns to A2.

## Decisions

- DD-1: Emulator first: the pinned candidate is the SDK emulator with `system-images;android-22;default;armeabi-v7a`. Current emulator builds may refuse 32-bit ARM guests on x86_64 hosts. The fallback order is an archived emulator build that still runs ARM32 TCG, then Genymotion 5.1 with ARM translation. The stock app loads ARM-only `.so` files, so an x86 image without translation is rejected. Task 1.1 settles the choice with a recorded probe result.
- DD-2: The emulator receives vendor packages and framework files extracted offline from `backups/partitions/mmcblk0p14` (system) using userspace ext4 tools (`debugfs rdump`, no sudo, no loop mount). Missing Rockchip services are replaced by stubs only where the app crashes without them.
- DD-3: The decompile toolchain is `apktool` (smali, rebuildable) plus `jadx` (read-only Java view). Changes live as ordered `patches/NNNN-*.patch` against the clean apktool tree. The rebuilt APK is never hand-edited.
- DD-4: Two deploy paths. Preflight picks one, and the user confirms it:
  - Path A (preferred, no root): if the stock APK signer equals the public AOSP test key that this `test-keys` build trusts, re-sign with that key and install it as a system-app update in `/data/app` with `pm install -r`. `/system` stays untouched. Rollback is `pm uninstall` of the update, which reverts to the `/system` copy.
  - Path B (root): if Path A is impossible and root is proven, swap files in `/system/app/xiaobaoTWSpeaker/` after `mount -o remount,rw /system`. The original files are kept in `/data/local/baobao-failover/orig/`.
- DD-5: Automatic failover runs on the device and does not depend on the target APK:
  - Path A: a tiny guard APK (`baobao-guard`, test-key platform signed) with its own `BOOT_COMPLETED` receiver. It keeps a boot counter and a health deadline. On failure it removes the update through PackageManager.
  - Path B: a boot hook script (`install-recovery.sh` or an equivalent `/system/etc` hook) that restores `orig/` when the counter passes the limit. The hook must be proven present in `init.rc` from the backed-up boot image first.
- DD-6: Health is defined as follows. Within `T_health=180 s` after boot, the target package processes are running, `wlan0` has an IPv4 address, ADB answers, there is no ANR or crash-loop entry for the package in logcat, and an audio playback probe succeeds. The guard writes a `healthy` marker. Two consecutive boots without the marker trigger a restore.
- DD-7: Storage gate: `/data` must keep at least 300 MiB free after staging (original about 71 MiB, plus the candidate, plus dalvik-cache). Below that, deployment is `not-run` and failover is never skipped silently.
- DD-8: The device stays read-only until the deploy gate. A4 runs only read commands, plus `adb root` only with explicit user approval, because it restarts adbd.
- **DD-9**: This plan is an enabling plan for the main line cloud/dependency-recon -> cloud/server-replica -> agent/voice-agent. Its emulator (A1) is reused by the recon dynamic capture, and the first functional patch (task 2.5) is chosen from the accepted recon report. Captive-portal Wi-Fi provisioning is deferred until device control is higher.
- **DD-10**: DD-1 resolved by task 1.1 probe (2026-11-29): option A (current emulator 37.1.10 build 16969890) cannot run the API 22 armeabi-v7a guest; it trampolines to a legacy emulator binary and exits NOT_FOUND (work/emu/boot-probe-optA.log). Option B, archived emulator 28.0.23 (build 5264690, engine classic, ARM32 TCG, zip sha256 6821047a...), boots system-images;android-22;default;armeabi-v7a headless to sys.boot_completed=1 in 107 s with guest abi armeabi-v7a (work/emu/boot-probe-optB.json). Option B is the chosen emulator; Genymotion+ARM translation stays an unexercised fallback.
- **DD-11**: User approved on 2026-11-30 an emulator-only test patch (patches/0001-emu-bt-null-guard.patch) that adds a null guard around BluetoothAdapter.getDefaultAdapter() in com/cmcm/xiaobao/speaker/hardware/bluetooth/d.java so the stock app survives the goldfish API 22 image, which has no Bluetooth HAL. The build is marked emu-only in its manifest and must never be deployed to the device; it does not satisfy gate G3 or task 2.5. The user also approved an emulator-only test that resolves jp-*.ainirobot.com to the live non-jp production IPs; the router and the device stay untouched.
- **DD-12**: User approved on 2026-11-30 a second emulator-only patch (patches/0002-emu-media-client-race-guard.patch). It null-guards field d in OrionMediaClient.a (OrionMediaClient.java:200), which a CONNECTIVITY_CHANGE fired before media_client init reaches through UpdateBoxStatusBiz/BoxStatus.initActionVod, so that the first launch is deterministic in emulator receipts. Like 0001 it is emu_only, debug-signed, deploy FORBIDDEN, and does not count for task 2.5 or gate G3. Also recorded for DD-4: the stock signer (cert sha256 2d370c21...) matches none of the AOSP public keys, so Path A (same-signer pm install -r) is not available with public keys.
- **DD-13**: Officer ruling 2026-11-30. First, task 1.3 counts as done through emulator-only patches 0001+0002 instead of service stubs. The stock APK needs a Bluetooth HAL that goldfish API 22 cannot provide, so code guards were the only route. Determinism proof: 3/3 wiped cold boots reached MainActivity on launch 1 with 0 FATAL and 0 deaths (receipts avd-20261130T030532Z, T031303Z, T032034Z; apk sha256 67bd6d55...). Second, the emulator baseline for task 3.2 is the emu0002 build, because the pristine APK cannot start in the emulator; on-device checks still use the pristine APK. Third, the regression runner treats an ANR as a warning, not a failure, unless it repeats in 2 of 3 boots, since ARM TCG saturates the CPU at startup.

## Risks / Trade-offs

- The emulator cannot run ARM32 guests on this host. Mitigation: DD-1 fallback order. If every option fails, A3 runs Java-layer-only checks, and the receipt marks native coverage `not-run`.
- The stock app crash-loops in the emulator because vendor services are missing. Mitigation: DD-2 stubs. The regression baseline is the stock APK's own emulator behaviour, not perfect function.
- The APK signer is not the test key, so Path A is impossible. Mitigation: Path B requires proven root and a proven boot hook. Without both, deployment is blocked and nothing is written.
- Signature mismatch with existing `/data/data` causes the package manager to refuse the install or wipe app data. Mitigation: preflight compares signers. The app data directory is backed up before the swap.
- A bad build breaks Wi-Fi or ADB through the app's Wi-Fi permissions. Mitigation: the guard and boot hook run independently of the target app. Two failed boots trigger a restore. The partition backup is the last resort, but it needs a physical recovery path that is still unproven.
- eMMC wear or power loss during the swap. Mitigation: copy to a temporary name, fsync, then rename atomically. The original files are never deleted before the health check passes.

## Critical Files

- `backups/apks/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk` — the pristine original. It is read-only input, and its sha256 is pinned in `backups/sha256sums.txt`.
- `backups/partitions/mmcblk0p14` — the system image, the source for emulator vendor files and the signer cross-check.
- `backups/partitions/mmcblk0p7` — the boot image, the source of `init.rc` for proving the boot hook.
- `backups/config/fstab.rk30board` — the mount flags evidence (no verity).
- `scripts/device/failover-deploy.sh` — the only path that writes to the device.
- `scripts/device/health-check.sh` — the definition of healthy (DD-6).
