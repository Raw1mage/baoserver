# Handoff: Shared NFS Media Library (`baoserver_shared-nfs-media-library`)

## Execution Contract
- Target lifecycle state: `planned` -> `implementing` -> `verified`.
- Scope: `baoserver/core/config*.py`, `baoserver/providers/media/{file_range.py,shared_store.py,media_ingest.py,media_gc.py,range_proxy.py}`, `baoserver/main.py`, `baoserver/portal/{playlists.py,playlist_routes.py,box_controls.py,box_controls_routes.py}`, `baoserver/portal/static/{playback_studio.js,box_alarms.js}`, `deploy/baoserver.toml.example`, and `baoserver/tests/`.
- Zero edits to foreign repositories (`/home/user/projects/ytlite`, `/home/user/projects/wuyangadmin`).

## Required Reads
- `plans/baoserver_shared-nfs-media-library/design.md` (`DD-1`..`DD-6`)
- `plans/baoserver_shared-nfs-media-library/data-schema.json`
- `plans/baoserver_shared-nfs-media-library/errors.md`
- `baoserver/providers/media/range_proxy.py` (lines 700-785)
- `baoserver/core/config_schema.py` (`MediaConfig`)

## Stop Gates In Force
1. **No Bloat on `range_proxy.py`**: `baoserver/providers/media/range_proxy.py` MUST stay `<= 800` LOC (target `<= 720` LOC) by delegating to `file_range.py` (`<= 220` LOC) and `shared_store.py` (`<= 400` LOC).
2. **Zero PII / Zero SQLite / Zero `flock` on NFS**: Only `v1/<vid[:2]>/<video_id>/{audio.m4a,cover.jpg,meta.json}` may live on `shared_media_dir`. All SQLite stays on CT 510 `mp0`.
3. **Read-Only Reader Safety (CT 105 `ro=1`)**: `meta.json` MUST be written last via same-dir `.tmp.<host>.<pid>.<uuid>` + `os.fsync()` + `os.replace()` with `0644` files and `0755` dirs.
4. **Layering & Security**: `0` upward imports (`core <- edge <- providers <- agent <- portal`), `0` SCC cycles, `0` JS `innerHTML`, `0` startup crashes when `shared_media_dir` is unmounted.

## Execution-Ready Checklist
- [x] IDEF0 (`idef0.A0.svg`, `idef0.A2.svg`, `idef0.A3.svg`) & GRAFCET (`grafcet.svg`) validated and rendered
- [x] `design.md`, `spec.md`, `data-schema.json`, `errors.md`, `observability.md`, `sequence.json`, `test-vectors.json`, `tasks.md` authored
- [x] `pkcs12` / `★main` sign-off on open design choices in `design.md` before `implementing` dispatch
