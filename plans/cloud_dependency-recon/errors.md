# Errors: cloud_dependency-recon

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| static-scan | ok | ok | static-endpoints.json written | scripts/recon/static-endpoints.sh exit 0 |
| static-scan | failed | failed | decompile or scan error | static-endpoints.sh exit 1 |
| static-scan | empty | empty | scan ran, no literal found for a component (endpoint is computed or native) | static-endpoints.json `components[].endpoints == []` |
| static-scan | not-run | not-run | pristine sha256 mismatch | static-endpoints.sh exit 2 |
| static-scan | n/a (literal search is deterministic) | indeterminate | — | n/a (deterministic) |
| userdata-extract | not-run | not-run | userdata encrypted (DD-5) | userdata-extract.sh exit 2 |
| userdata-extract | ok | ok | files extracted | userdata-extract.sh exit 0 |
| userdata-extract | failed | failed | debugfs error | userdata-extract.sh exit 1 |
| userdata-extract | empty | empty | app data directory absent from the image | userdata-extract.sh exit 3 |
| userdata-extract | n/a (deterministic) | indeterminate | — | n/a (deterministic) |
| netwatch | ok | ok | snapshots written | device-netwatch.sh exit 0 |
| netwatch | failed | failed | ADB lost mid-run | device-netwatch.sh exit 1 |
| netwatch | not-run | not-run | device unreachable at start | device-netwatch.sh exit 2 |
| netwatch | empty | empty | no external socket in window | snapshot file with zero rows |
| netwatch | unknown-owner | indeterminate | socket seen, owner unreadable as shell | entry `process: unknown`, snapshot timestamp |
| emu-capture | ok | ok | flows captured | emu-mitm.sh exit 0 |
| emu-capture | failed | failed | proxy or AVD error | emu-mitm.sh exit 1 |
| emu-capture | not-run | not-run | emulator unavailable | emu-mitm.sh exit 2 |
| emu-capture | empty | empty | scenario ran, no traffic | flows file with zero flows |
| emu-capture | pinned | indeterminate | TLS refused only under proxy | DependencyEntry.tls = pinned |
| liveness | alive | ok | endpoint responds | DependencyEntry.liveness + probed_at |
| liveness | dead | failed | no DNS answer or connect refused/timeout | DependencyEntry.liveness + probed_at |
| liveness | changed | indeterminate | responds, but differently from captured behaviour | DependencyEntry.liveness + probed_at |
| liveness | not-run | not-run | endpoint not probed (computed address or probe limit) | DependencyEntry.liveness |
| liveness | n/a (every probed endpoint gets a value) | empty | — | n/a (every probed endpoint gets a value) |

## Error Catalogue

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| RECON_PRISTINE_MISMATCH | input image or APK sha256 differs from backups/sha256sums.txt | exit 2 | re-verify the backups |
| RECON_USERDATA_ENCRYPTED | userdata image is not plain ext4 | exit 2 | rely on passive and dynamic evidence |
| RECON_DEVICE_UNREACHABLE | ADB connect fails | exit 2 | user checks the device and Wi-Fi |
| RECON_EMU_UNAVAILABLE | apk-mod-pipeline emulator not ready | exit 2 | wait, or record dynamic evidence as not-run |
| RECON_SECRET_LEAK_GUARD | a report or tracked file contains a value from work/recon/secret/ | build-map.sh exit 1 | scrub before writing |
