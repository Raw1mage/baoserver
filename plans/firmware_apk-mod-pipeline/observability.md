# Observability: firmware_apk-mod-pipeline

## Events

- `build.done` — `work/receipts/build-<sha>.json` after each build (BuildManifest).
- `regression.done` — `work/receipts/regression-<sha>-<mode>.json` per run.
- `preflight.done` — `work/receipts/preflight-<UTC>.json`.
- `deploy.start` / `deploy.installed` / `deploy.healthy` / `deploy.restored` — appended to `/data/local/baobao-failover/log` on device and pulled to `work/receipts/device-log-<UTC>.txt`.
- `guard.boot` — one line per boot with boot_count and marker state.

## Metrics

- Package PSS per process (`dumpsys meminfo com.cmcm.xiaobao.speaker.taiwan`) before and after deploy.
- Boots-until-healthy and time from `BOOT_COMPLETED` to `healthy` marker (target < 180 s).
- `/data` free MiB before staging, after staging, after cleanup.
- Emulator regression: crash count, alive processes, native libs loaded / failed.
