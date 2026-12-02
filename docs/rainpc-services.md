# `rainpc` AI Services & SSH Tunnel Topology

Status snapshot as of **2026-12-02 11:18 +08:00**.
Sources: `aiotcare ★main` (`ses_e176b112effesIGBLa5TUei0DU`, `wo=Q3-rainpc-services-tunnel`), `llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`, `wo=Q4-rainpc-v1-deployed-details`, `wo=R1-rainpc-baobao-tokens`), `wuyangadmin ★main` (`wo=R1-ct510-rainpc-tunnel`, `wo=R1-ct510-rainpc-token-stage`), and CT 510 live benchmark (`wo=R3-ct510-rainpc-live-eval`, `work/baoserver/rainpc-eval/receipt.json`).
Policy: strictly non-secret reference — zero tokens, passwords, or private keys belong in this file.

## 1. Status Separation

| Scope | Owner / Work Order | State (2026-12-02 11:18 +08:00) | Notes |
|---|---|---|---|
| Host GPU runtime + CT 508 SSH tunnel | `wuyangadmin ★main` (`wo_aiotcare_rainpc_infra_prep_20261202`) | **Verified live** | Bare-metal Docker CDI runtime and CT 508 systemd tunnel active |
| 6 core AI microservices (`:8200–:8206` behind Caddy, 8 containers) | `llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`, `wo=Q4-rainpc-v1-deployed-details`) | **Verified live** | `GET :8200/healthz` returns `200`, `ok: true`; measured VRAM & speeds recorded in §6 |
| CT 510 (`baoserver`) SSH tunnel + dedicated `baobao` tokens | `wuyangadmin` (`wo=R1-ct510-rainpc-tunnel`, `wo=R1-ct510-rainpc-token-stage`) + `llmserver` (`wo=R1-rainpc-baobao-tokens`) | **Verified live** | `baoserver-rainpc-tunnel.service` (`127.0.0.1:8200–8202` ONLY) + `/etc/baoserver/rainpc-{health,stt,llm}.token` (`0640 root:baoserver`) |
| CT 510 live benchmark (`:8200` health, `:8201` STT, `:8202` LLM + OpenAI `tools`) | `baobao` (`wo=R3-ct510-rainpc-live-eval`, `work/baoserver/rainpc-eval/receipt.json`) | **Verified live** | `:8201` 12/12 `HTTP 200` (`4/5` real mic commands); `:8202` 5/5 PASS (cold `3.3 s`, warm `~0.9–1.1 s`, 2-round `2.6 s`) |
| Live speaker-to-CT-510 `llm_direct` integration & full Mandarin WER | `baobao` | **Pending P1–P3 wiring** | `baoserver` service not yet switched/restarted onto `rainpc`; speaker untouched during `R3` eval |

## 2. Host Specifications (`rainpc`)

| Item | Specification |
|---|---|
| OS | Bare-metal Ubuntu 26.04.1 LTS |
| CPU | AMD Ryzen 7 9700X (8C / 16T) |
| RAM | 59 GiB total (`12 / 59 GiB` used, `46 GiB` free post-deploy) |
| Storage | 1.5 TiB free SSD (`/srv/aiotcare`, `/srv/models`) |
| GPU | 1× NVIDIA RTX PRO 4000 Blackwell SFF (`24,467 MiB` VRAM, CUDA 13.2, `sm_120`) |
| Container runtime | Docker + `nvidia-container-toolkit 1.20.2-1` (`mode = "cdi"`, `default-runtime = "nvidia"`) |

## 3. Deployed Service & Port Table (`rainpc 127.0.0.1:8200–8213`)

All v1 services follow a strict **non-China** open-weights policy. Caddy (`caddy:2-alpine`) terminates Bearer auth on `127.0.0.1:8200–8206` with all backend containers isolated on Docker `internal: true` networks.

| Port | Service | Stack / Model | Endpoints, Flags & Limits | v1 Status / Notes |
|---|---|---|---|---|
| `8200` | Gateway Health | Caddy health endpoint | `GET /healthz` (`200` all-green / `503` degraded; Bearer required; reports 6 services + `:8212` GPU state) | **LIVE** (`Up 6 hours`) |
| `8201` | STT (`zh-TW`) | Custom FastAPI + `faster-whisper 1.2.1` + `ctranslate2 4.9.1` (`float16` on `sm_120`, `STT_MODEL_TTL=-1` resident; **replaced `speaches`**) | `POST /v1/audio/transcriptions`, `GET /v1/models`, `GET /healthz`; default model `MediaTek-Research/Breeze-ASR-25` (aliases `breeze-asr-25`, `whisper-1`; others `404`); `50 MB / 300 s`, single `_lock` (1 concurrent), `:8212` gated | **LIVE**; CT 510 eval (`R3`, 12/12 `HTTP 200`): `processing_s 0.175–0.267 s`, real Baobao mic commands `4/5` exact intent/number, `sherpa_vits` synth `1/5` (§6) |
| `8202` | Unified VLM + Text LLM | `llama.cpp b12888` native `sm_120a` + `llama-swap v278` (`Gemma 4 12B Q8_0 + mmproj Q8_0`, Apache-2.0) | `POST /v1/chat/completions`, `POST /v1/completions`, `GET /v1/models`, `GET /healthz`; model `gemma-4-12b-it` (alias `gemma-4-12b`); `-c 16384 -np 1 --jinja -fa on --reasoning-budget 0`, `ttl: 300`, `30 MB / 600 s`, streaming + `image_url` data URI | **LIVE**; CT 510 eval (`R3`, 5/5 PASS): cold `3.3 s`, warm `~0.9–1.1 s`, 2-round tool `2.6 s`, clean `tools` / zero spurious `tool_calls` (§6) |
| `8203` | Embedding + Rerank | `intfloat/multilingual-e5-large` (1024-dim) + `nvidia/llama-nemotron-rerank-1b-v2` | CPU; `POST /v1/embeddings`, `POST /v1/rerank`; `10 MB / 300 s` | **LIVE** |
| `8204` | Document OCR | `IBM Docling` locked to `EasyOCR ch_tra+en` (zero RapidOCR / PaddleOCR) | CPU; `POST /v1/ocr` (alias `/v1/convert`); `50 MB / 900 s` | **LIVE** |
| `8205` | PII De-identification | `Microsoft Presidio` + `CKIP NER` + TW rules (zero `spacy-pkuseg`) | CPU; `POST /v1/analyze`, `POST /v1/anonymize`; `5 MB / 120 s` | **LIVE** |
| `8206` | VAD + Diarization | `Silero VAD` + `pyannote/speaker-diarization-3.1` & `segmentation-3.0` | CPU; `POST /v1/vad`, `POST /v1/diarize`; `100 MB / 300 s` | **PARTIAL LIVE**: `/v1/vad` live; `/v1/diarize` returns `503` (pending HF read token accepted) |
| `8207` | Image Generation | ComfyUI + FLUX.1-schnell | — | **NOT DEPLOYED / connection refused** |
| `8208` | TTS | — | — | **NOT DEPLOYED / connection refused** (zero open-weights `zh-TW` passed non-China audit; BreezyVoice/Breeze2-VITS derive from CosyVoice/modelscope; Kokoro-82M/MeloTTS/F5-TTS/Chatterbox/XTTS-v2 failed audit) |
| `8209` | Phase-2 Taiwanese ASR | `Breeze-ASR-26` | — | **NOT DEPLOYED / connection refused** (reserved) |
| `8210–8213` | `rainpc`-internal only | `llama-swap` upstream, ops unload (`:8211`), `:8212` VRAM arbiter sidecar, `:8213` GPU metrics | Internal only | **NOT forwarded** (strictly prohibited over tunnels) |
| `11434` | Legacy Ollama | Owned by `shared-user`, mixed models | Idle, 0 VRAM | Untouched, **NOT forwarded**, **NOT used** |

## 4. SSH Tunnel Topology & CT 510 (`baoserver`) Reachability

- `rainpc` sits at an external site (`192.168.51.36/24`) and is **not** directly reachable from `192.168.50.0/24` LAN or `wg-tunnel` (`10.208.1.14`). SSH access traverses jump host `jump-host` (`203.0.113.101:2222`).
- The existing verified tunnel runs on **CT 508 (`192.168.50.88`)** as `systemd` unit `aiotcare-rainpc-tunnel.service` (`enabled`, `active`):
  - Restart & SSH flags: `Restart=always`, `RestartSec=5`, `BatchMode yes`, `IdentitiesOnly yes`, `StrictHostKeyChecking yes`, `ExitOnForwardFailure yes`, `ServerAliveInterval 30`, `ServerAliveCountMax 3`.
  - Connects as user `tunnel-user` with a restricted key (`permitopen="127.0.0.1:8200"..="127.0.0.1:8209"`) and binds strictly to CT 508 `127.0.0.1:8200–8209`.
- **CT 510 (`baoserver`, `192.168.50.12`) tunnel — VERIFIED LIVE (`wuyangadmin` `wo=R1-ct510-rainpc-tunnel`):**
  - `systemd` unit `baoserver-rainpc-tunnel.service` (`enabled`, `active (running)`).
  - Binds strictly to loopback `127.0.0.1:8200–8202` ONLY (`8203–8213` closed, zero `0.0.0.0` listeners) using a restricted `permitopen` key on `rainpc` user `tunnel-user`.
  - CT 510 does not touch CT 508's `127.0.0.1` tunnel.

## 5. Authentication, Audio I/O & CT 510 Token Staging

- **Bearer auth:** Caddy enforces `Authorization: Bearer <token>` on `8200–8206` and strips the client token before forwarding to internal backends. Missing, invalid, or cross-service tokens return `HTTP 401 {"error":{"code":"unauthorized"}}` with `WWW-Authenticate: Bearer`. Per-service A/B rotatable tokens live on `rainpc:/srv/aiotcare/secrets/` (`0600 tunnel-user:tunnel-user`).
- **CT 510 (`baoserver`) dedicated revocable `baobao` A/B Bearer tokens — VERIFIED LIVE (`llmserver` `wo=R1-rainpc-baobao-tokens`, staged via SSH pipe by `wuyangadmin` `wo=R1-ct510-rainpc-token-stage`):**
  - `/etc/baoserver/rainpc-health.token` (`0640 root:baoserver`, `:8200/healthz` -> `200 ok=True`)
  - `/etc/baoserver/rainpc-stt.token` (`0640 root:baoserver`, `:8201/v1/models` -> `200 MediaTek-Research/Breeze-ASR-25`)
  - `/etc/baoserver/rainpc-llm.token` (`0640 root:baoserver`, `:8202/v1/models` -> `200 gemma-4-12b-it`)
  - Future port expansion follows the same two-step pattern: `wuyangadmin ★main` (`ses_028a24dd1ffebqDBwLsUYHW59p`) for tunnel `permitopen` (strictly never `8210–8213`) and `llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`) for dedicated `baobao` Caddy token slots (`0600`, never in git).
- **STT (`:8201`) input & parameters:** `POST /v1/audio/transcriptions` (`multipart/form-data`). Server converts input via `ffmpeg -i <file> -ac 1 -ar 16000 -f f32le -` (`wav`/`ogg`/`mp3`/`m4a`/`flac`; decode failure returns `HTTP 415`) and runs `faster-whisper` with `beam_size=5`, `vad_filter=False`. Form fields: `file` (required), `model` (`MediaTek-Research/Breeze-ASR-25` default, aliases `breeze-asr-25`, `whisper-1`), `language` (default `"zh"`), `prompt` (`initial_prompt`), `temperature` (`0.0`), `response_format` (`"json"` | `"text"` | `"verbose_json"`, which includes `processing_s`).

## 6. Measured VRAM, Latency, Live Benchmark & Relevance to `baoserver`

### Measured VRAM & Host State (`nvidia-smi` total `24,467 MiB`)
- **VRAM footprints:** idle `15 MiB` used / `23,974 MiB` free; STT-only resident (`STT_MODEL_TTL=-1`): **`4,001 MiB` used / `19,988 MiB` free** (`4,003 MiB` used / `19,986 MiB` free at `R3` pre-eval `:8200/healthz`, `stt: true`, `llm: false`); STT + `Gemma 4 12B Q8_0` + `mmproj` (`16K ctx`): **`17,526 MiB` used / `6,463 MiB` free**; after `:8211` unload: `247 MiB` used / `23,742 MiB` free.

### Measured Live CT 510 Benchmark (`wo=R3-ct510-rainpc-live-eval`, `work/baoserver/rainpc-eval/receipt.json`)
- **`:8200/healthz`:** `HTTP 200` (`192.1 ms`), reporting all 6 services healthy and `:8212` arbiter `4,003 MiB` used / `19,986 MiB` free (`stt: true`, `llm: false` pre-eval).
- **`:8201` STT (`MediaTek-Research/Breeze-ASR-25`, `language="zh"`, `verbose_json`):**
  - `12/12` `HTTP 200`; server GPU `processing_s` **`0.175–0.267 s`**, wall-clock via CT 510 tunnel **`493.9–1,527.3 ms`**.
  - Real Baobao mic command recordings: **4/5** preserved exact intent/number (`音量調到 5`, `噢 音量調到 3`, `音量調到 10`, `來囉音量調到 3`; 1 clip `音量調到五` -> `喔音量調高`).
  - Real 1 s wake-word clips (`小豹小豹`) produced phonetic near-homophones (`小霸小霸`, `下班下班`).
  - Synthetic `sherpa_vits` (`vits-icefall-zh-aishell3`) voice degraded ASR accuracy (**1/5** exact: `今天天氣很好`).
- **`:8202` LLM (`gemma-4-12b-it`, `--jinja --reasoning-budget 0`, OpenAI `tools`) — 5/5 PASS:**
  - Cold load + plain Q&A (`台北101`): **`3,304.8 ms`** (`finish_reason=stop`, concise Traditional Chinese).
  - Warm `tools` device command (`把音量調到五`): **`898.5 ms`** -> `set_volume({"level": 5})`.
  - Warm `tools` weather (`明天台北天氣怎麼樣`): **`1,097.2 ms`** (299 prompt tokens KV-cached) -> `get_weather({"day_offset": 1, "location": "台北市"})`.
  - Warm `tools` attached, plain Q&A (`地球到月球大約多遠？`): **`927.7 ms`** -> `tool_calls: null` (zero spurious tool calls), `"地球到月球的距離大約是 38 萬公里。"`.
  - 2-round tool result completion (`Probe C + E`): **`2,591.4 ms` total** (`1,097.2 + 1,494.2 ms`), natural spoken Traditional Chinese weather summary.
  - Throughput baseline (`Q4`): hot prompt `296 tok/s`, generation `29.8 tok/s`, cold start ~`4 s` after 300 s idle.

### Operational Limits & Mitigated Pitfalls
- **VRAM arbiter (`:8212`, Caddy `forward_auth` on `:8201`/`:8202`):** allows already-loaded models directly; for cold load requires `live_free_mib - 1500 >= need_mib` (`15,000` LLM, `4,500` STT), otherwise returns `HTTP 503` + `Retry-After: 30` + `{"error":{"code":"vram_insufficient",...}}` (verified against external GPU load; prevents OOM). Callers must fail cleanly and report `503` without silent fallback.
- **Single-slot & multi-tenant contention:** `-np 1` single-slot queueing on `:8202` and single `_lock` on `:8201`, shared across `aiotcare` and `shared-user` legacy Ollama (`:11434`) on a multi-tenant host (`shared-user`, `tunnel-user-1`, `tunnel-user`).
- **Mitigated pitfalls:** Blackwell `sm_120` disables CTranslate2 INT8 (STT runs `float16` with `ctranslate2 4.9.1`); Ubuntu 26.04 cgroup v2 `daemon-reload` GPU drop is fixed via CDI (`nvidia-container-toolkit 1.20.2-1`).

### Implications for `baoserver`
- **STT (`:8201`, `Breeze-ASR-25`):** live-verified from CT 510 (`processing_s 0.175–0.267 s`, `494–1,527 ms` total via tunnel, `4/5` exact on real Baobao mic commands; Arabic numerals such as `"5"`, `"3"`, `"10"` are emitted and must normalize with Chinese numerals in `rules.py`).
- **LLM (`:8202`, `Gemma 4 12B`):** directly compatible with `baoserver/agent/llm_direct.py` `api="openai"` (`/v1/chat/completions`), passes OpenAI `tools` function calling cleanly (**5/5 PASS**, zero spurious `tool_calls`), and fits comfortably inside even the stock `6 s` speaker window (cold `3.3 s`, warm 1-round `~0.9–1.1 s`, 2-round tool `~2.6 s`) — ready for live `baoserver` `llm_direct` (`api="openai"`) deployment, with D-2 async lifecycle (`「稍等」` + `「剛剛呢」` replay) covering any `-np 1` queue or cold-load overrun.
- **TTS (`:8208` unavailable):** `:8208` is confirmed not deployed on `rainpc`, so Vertex AI `gemini-2.5-flash-preview-tts` via `cmsgw` Wave 1A remains the primary human-grade TTS path for `baoserver`.

## 7. Cross-Repo Ownership & Reference Index

| Repo / Role | Session ID | Owns |
|---|---|---|
| `aiotcare ★main` | `ses_e176b112effesIGBLa5TUei0DU` | Consumer & service requirements |
| `wuyangadmin ★main` | `ses_028a24dd1ffebqDBwLsUYHW59p` | `MANAGED_HOSTS.md`, host GPU runtime, CT SSH tunnels |
| `llmserver ★main` | `ses_e1828550cffet3TGECVheT49d6` | Microservice compose, verified endpoint contract, `baobao` Caddy token slots; live implementation at `rainpc:/srv/aiotcare/` (no standalone `rainpc` v1 contract doc in `llmserver/docs/` yet — `breeze_asr_api_guide_v1.2.docx` targets external non-Blackwell hosts and diverges from `rainpc`) |
