# Errors: firmware_apk-mod-pipeline

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| emu-setup | ok | ok | AVD boots with vendor layer | scripts/emu/create-avd.sh exit 0 |
| emu-setup | failed | failed | setup error or EMU_ARM32_UNAVAILABLE | scripts/emu/setup-sdk.sh, create-avd.sh exit 1 |
| emu-setup | not-run | not-run | host prerequisite missing (KVM, disk) | scripts/emu/setup-sdk.sh exit 2 |
| emu-setup | n/a (boot either succeeds or fails within timeout) | empty | — | n/a (no artifact-less success) |
| emu-setup | n/a (timeout maps to failed) | indeterminate | — | n/a (timeout maps to failed) |
| apk-build | ok | ok | signed APK + BuildManifest written | scripts/apk/build.sh exit 0 |
| apk-build | failed | failed | patch apply, apktool, zipalign or sign failure | scripts/apk/build.sh exit 1 |
| apk-build | not-run | not-run | pristine sha256 mismatch guard | scripts/apk/decompile.sh exit 2 |
| apk-build | empty | empty | zero patches (no-op build), flagged in manifest | BuildManifest.patches == [] |
| apk-build | n/a (deterministic) | indeterminate | — | n/a (deterministic) |
| regression | pass | ok | no new crash class, no lost process vs baseline | RegressionReceipt.verdict |
| regression | fail | failed | regression vs baseline | RegressionReceipt.verdict |
| regression | not-run | not-run | AVD unavailable or native coverage skipped | RegressionReceipt.verdict / native_libs |
| regression | n/a (receipt always lists collected data) | empty | — | n/a (receipt always lists collected data) |
| regression | indeterminate | indeterminate | baseline itself unstable (crash classes differ across 2 baseline runs) | RegressionReceipt.verdict + generated_at |
| preflight | A or B | ok | exactly one deploy path proven | PreflightReport.deploy_path |
| preflight | none | failed | DEPLOY_NO_PATH | PreflightReport.deploy_path |
| preflight | not-run | not-run | device unreachable | scripts/device/preflight.sh exit 2 |
| preflight | n/a (report always written) | empty | — | n/a (report always written) |
| preflight | root=not-run | indeterminate | Path B undecidable until G2 approval | PreflightReport.root |
| deploy | healthy | ok | 2 healthy boots, failover still armed | /data/local/baobao-failover/log |
| deploy | restored | failed | health failed, original restored and verified | /data/local/baobao-failover/log |
| deploy | not-run | not-run | receipt, storage or approval gate refused; no device write | scripts/device/failover-deploy.sh exit 2 |
| deploy | n/a (a deploy always installs or refuses) | empty | — | n/a (a deploy always installs or refuses) |
| deploy | pending | indeterminate | inside the health window; boot_count is the freshness stamp | /data/local/baobao-failover/state |

## Error Catalogue

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| EMU_ARM32_UNAVAILABLE | no DD-1 emulator option boots an ARM32 guest | setup-sdk.sh exit 1 | try next DD-1 option; else user decision |
| EMU_VENDOR_MISSING | stock app crashes on a missing vendor class/service | regression.sh baseline log | add stub per DD-2 |
| APK_PRISTINE_MISMATCH | input APK sha256 differs from backups/sha256sums.txt | decompile.sh exit 2 | re-extract from mmcblk0p14 |
| APK_BUILD_FAILED | patch, apktool, zipalign or apksigner error | build.sh exit 1 | revise patch |
| DEPLOY_NO_RECEIPT | candidate sha256 has no pass receipt | failover-deploy.sh exit 2 | run regression |
| DEPLOY_STORAGE_LOW | /data free < 300 MiB after staging | failover-deploy.sh exit 2 | free space or user decision |
| DEPLOY_NO_PATH | neither Path A nor Path B proven | preflight report | prove signer or root (G2) |
| DEPLOY_SIGNATURE_CONFLICT | pm refuses update due to signer mismatch | pm install output | back to preflight; never force-uninstall stock |
| RESTORE_VERIFY_FAILED | restored files do not match orig SHA256SUMS | rollback.sh exit 1 | stop; manual recovery from backups/ |
