# baoserver LXC Deployment (CT 510)

This directory holds the deployment artifacts for Proxmox CT 510 (`baoserver`, `192.168.50.12`).

## Host layout (CT 510)

- OS: Debian 12 (bookworm), 4 vCPU, 3 GiB RAM, `16 GiB` rootfs (`local-lvm`), `10 GiB` `mp0` mounted at `/srv/baoserver`.
- Service user: `baoserver` (system account, `/usr/sbin/nologin`, home `/srv/baoserver`).
- Code & venv (rootfs):
  - `/opt/baoserver/baoserver/` — tracked `baoserver` Python package (no `work/`, no secrets).
  - `/opt/baoserver/vendor/ytlite/ytlite_core/` — **explicitly bundled** pinned Git submodule (`8406829ee85170edade755c497b0aba700e30667`), copied alongside tracked source because `git archive HEAD` omits submodule directories.
  - `/opt/baoserver/venv/` — Python 3.11 venv (`h2`, `numpy`, `sherpa-onnx==2.0.3`, `httpx>=0.25`, `yt-dlp>=2026.11.23`, editable `-e /opt/baoserver/vendor/ytlite`), plus Debian `libopus0`, `ffmpeg`, and `/usr/local/bin/deno`.
- Data volume (`mp0` `/srv/baoserver/`):
  - `/srv/baoserver/models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/` (`model.int8.onnx`, `tokens.txt`)
  - `/srv/baoserver/models/vits-icefall-zh-aishell3/` (`model.onnx`, `lexicon.txt`, `tokens.txt`, `rule.far`, `*.fst`)
  - `/srv/baoserver/media/` (`m1.mp3`, non-secret audio fixture)
  - `/srv/baoserver/shared-media/` (optional NFS mount shared `ro` with sibling media services; configured via `[media].shared_dir`)
  - `/srv/baoserver/state/` (`0750 baoserver:baoserver`)
  - `/srv/baoserver/log/` (`baoserver.jsonl`, `error.jsonl`, `0750 baoserver:baoserver`)
- Runtime config & TLS (`/etc/baoserver/`, `0750 root:baoserver`):
  - `/etc/baoserver/baoserver.toml` (`0640 root:baoserver`)
  - `/etc/baoserver/rules.json` (`0640 root:baoserver`)
  - `/etc/baoserver/tls/leaf-chain.pem` (`0640 root:baoserver`)
  - `/etc/baoserver/tls/leaf.key` (`0640 root:baoserver`)

## Provisioning summary

1. Install OS deps & remove unused MTA (`exim4` / `postfix`):
   `apt-get update && apt-get install -y --no-install-recommends libopus0 ffmpeg rsync ca-certificates logrotate && apt-get purge -y postfix exim4 exim4-base exim4-config`
2. Verify JS runtime `/usr/local/bin/deno --version` and `ffmpeg -version` for YouTube standalone / `yt-dlp` extraction.
3. Bundle code + submodule cleanly (`git archive HEAD` omits submodules — explicitly sync `vendor/ytlite/ytlite_core/` & `vendor/ytlite/pyproject.toml` into `/opt/baoserver/vendor/ytlite/`).
4. Create `baoserver` user and directory permissions.
5. Create Python 3.11 venv `/opt/baoserver/venv` and install `h2>=4.1,<5`, `numpy>=1.26`, `sherpa-onnx==2.0.3`, `"httpx>=0.25"`, `"yt-dlp>=2026.11.23"`, and `pip install --no-deps -e /opt/baoserver/vendor/ytlite`.
6. Stage models directly onto CT `/srv/baoserver/models/` (lands on `mp0` `local-lvm`, never PVE `/`).
7. Copy `deploy/systemd/baoserver.service` (allows optional `rw` on `-/srv/baoserver/shared-media` under `ProtectSystem=strict`) to `/etc/systemd/system/baoserver.service`, run `systemctl daemon-reload`, and copy `deploy/logrotate/baoserver` to `/etc/logrotate.d/baoserver`.
8. Place `/etc/baoserver/baoserver.toml`, `/etc/baoserver/rules.json`, and runtime TLS certs (`0640 root:baoserver`), then `systemctl enable --now baoserver`.

## Operations & verification

- `systemctl status baoserver`
- `/opt/baoserver/venv/bin/python -c "import ytlite_core, httpx, yt_dlp; print(ytlite_core.__version__)"`
- `curl -sf http://127.0.0.1:8121/readyz`
- `ss -ltn` (expect only `22`, `443`, `80`, `8888`, `8003`, and `127.0.0.1:8121`)
- From WSL: `check_vectors.py --no-spawn --mux-port 443` / direct ports check against `192.168.50.12`.
