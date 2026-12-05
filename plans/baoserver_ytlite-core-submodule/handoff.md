# Handoff: baoserver_ytlite-core-submodule

## Execution Contract

- **Upstream Pinned Commit Ready (`T1` Done)**: `ytlite ★main` pushed `ytlite-core==0.1.0` to `git@github.com:Raw1mage/ytlite_i6plus.git` `main` @ `8406829ee85170edade755c497b0aba700e30667`. Next step is `T2`: `git submodule add` at `vendor/ytlite`.
- **Host Stdlib Test Isolation**: `ytlite_bridge.py` MUST lazily import `ytlite_core.client` / `httpx` (with `vendor/ytlite` `sys.path` fallback) and bridge async calls via a bounded thread/event-loop helper so `/usr/bin/python3` stdlib tests pass without global `httpx`/`yt-dlp` and `ThreadingHTTPServer` never deadlocks.
- **Dual-Mount Curation UI**: `ytlite_curation.js` (`<= 350` LOC, zero `innerHTML`) mounts on **both** `/portal/media#discover` (all `ytlite_entitled` users, preserving `#disc-search-query`/`#disc-search-btn`) and `/portal/ytlite` (owners).
- **CT 510 Deploy Packaging**: Update `deploy/lxc/README.md` with `/opt/baoserver/venv` (`httpx>=0.25 yt-dlp>=2026.11.23`, `-e vendor/ytlite`), `deno` binary, `ffmpeg`, and explicit `vendor/ytlite/ytlite_core/` archive step (since `git archive` skips submodules).

## Required Reads

- `plans/baoserver_ytlite-core-submodule/idef0.json`
- `plans/baoserver_ytlite-core-submodule/grafcet.json`
- `plans/baoserver_ytlite-core-submodule/design.md`
- `plans/baoserver_ytlite-core-submodule/data-schema.json`
- `plans/baoserver_ytlite-core-submodule/test-vectors.json`

## Stop Gates In Force

- **Upstream Push Gate**: `git submodule add` is blocked until `ytlite` `origin/main` contains `ytlite_core` (`pyproject.toml` + `ytlite_core/`).
- **Plan Review Gate**: Do not start Wave 1 edits until `pkcs12` / `★main` approves `plans/baoserver_ytlite-core-submodule/`.

## Execution-Ready Checklist

- [x] IDEF0 (`A0` -> `A1..A4`) and GRAFCET (`S0..S4`) validated and rendered via `specbase_diagram_validate` / `specbase_diagram_generate`.
- [x] `proposal.md`, `design.md`, `data-schema.json`, `errors.md`, `test-vectors.json`, `tasks.md` authored without scaffold markers.
- [x] Upstream `ytlite-core==0.1.0` pushed to `origin/main` @ `8406829ee85170edade755c497b0aba700e30667`.
- [x] `pkcs12` / `★main` approves `plans/baoserver_ytlite-core-submodule/` and Wave 0–3 (`T1..T9`, `TV-1..TV-6`) passed all ★main verification gates (`verified`).
