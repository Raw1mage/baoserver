# Spec: firmware_apk-mod-pipeline

## Purpose

Guarantee that no modified build of the stock XiaoBao speaker APK reaches BAOBAO until it has been reproduced and regression-checked in an emulator. A deployed build must also be reverted automatically to the original when it fails the health definition, without relying on the modified APK itself.

## Requirements

### Requirement: Emulator reproduction

The pipeline SHALL boot an API 22 ARM-capable emulator and launch the stock APK with vendor files from the system backup. It SHALL record a baseline receipt of the stock APK's own behaviour.

#### Scenario: Stock baseline recorded

- **WHEN** `scripts/emu/create-avd.sh` and `scripts/emu/regression.sh --baseline` run on the pristine APK
- **THEN** a baseline receipt lists package processes, crash or ANR entries, and loaded native libraries, with exit 0

#### Scenario: No ARM32 emulator available

- **WHEN** every DD-1 emulator option fails to boot
- **THEN** the setup exits with `EMU_ARM32_UNAVAILABLE`, and native coverage is reported `not-run`, never `ok`

### Requirement: Reproducible APK modification

Every modification SHALL exist as an ordered patch against the clean apktool tree. The build SHALL be reproducible from the pristine APK plus `patches/`.

#### Scenario: Rebuild from patches

- **WHEN** `scripts/apk/build.sh` runs on a clean tree
- **THEN** it produces a signed and zipaligned APK, and records its sha256 together with the applied patch list

### Requirement: Emulator gate before device

The device deploy SHALL refuse any candidate APK without a passing emulator receipt whose sha256 matches.

#### Scenario: Candidate without receipt

- **WHEN** `failover-deploy.sh` receives an APK whose sha256 has no `pass` receipt
- **THEN** it exits with `DEPLOY_NO_RECEIPT` and makes no device write

### Requirement: Automatic failover

A deployed candidate SHALL be reverted to the original APK when the DD-6 health definition fails on 2 consecutive boots. The revert SHALL be executed by the guard or boot hook, never by the candidate APK.

#### Scenario: Crash-looping candidate

- **WHEN** the candidate prevents the `healthy` marker on 2 consecutive boots
- **THEN** the original APK is restored, the third boot reaches `healthy` with the original sha256, and a restore event is logged

#### Scenario: Insufficient storage

- **WHEN** `/data` free space would drop below 300 MiB after staging
- **THEN** the deploy exits `not-run` with `DEPLOY_STORAGE_LOW` before any write

## Acceptance Checks

- [ ] A stock baseline receipt exists, produced on the emulator.
- [ ] At least one patch rebuilds reproducibly, giving the same sha256 on 2 consecutive builds.
- [ ] The candidate passes the emulator regression, with a receipt recorded.
- [ ] The preflight report names exactly one deploy path, A or B, with evidence.
- [ ] A forced-failure drill on the device restores the original automatically. The drill runs only after user approval.
- [ ] After the drill, the original APK sha256 on the device equals the backup sha256.
