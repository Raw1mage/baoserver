# `rainpc` AI Services & SSH Tunnel Topology

Status snapshot as of **2026-12-02 08:46 +08:00**.
Sources: `aiotcare ★main` (`ses_e176b112effesIGBLa5TUei0DU`, `wo=Q3-rainpc-services-tunnel`) and `llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`, `wo=Q4-rainpc-v1-deployed-details`).
Policy: strictly non-secret reference — zero tokens, passwords, or private keys belong in this file.

## 1. Status Separation

| Scope | Owner / Work Order | State (2026-12-02 08:46 +08:00) | Notes |
|---|---|---|---|
| Host GPU runtime + CT 508 SSH tunnel | `wuyangadmin ★main` (`wo_aiotcare_rainpc_infra_prep_20261202`) | **Verified live** | Bare-metal Docker CDI runtime and CT 508 systemd tunnel active |
| 6 core AI microservices (`:8200–:8206` behind Caddy, 8 containers) | `llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`, `wo=Q4-rainpc-v1-deployed-details`) | **Verified live** (`Up 6 hours`) | `GET :8200/healthz` returns `200`, `ok: true`; measured VRAM & LLM speeds recorded in §6 |
| Tool calling, hot STT, Baobao WER, CT 510 access | `llmserver` / `wuyangadmin` / `baobao` | **Not yet measured / Pending** | `gemma-4-12b-it` OpenAI `tools` quality under `--reasoning-budget 0`; hot pure STT latency & real Baobao mic Mandarin WER; CT 510 tunnel + dedicated `baobao` token |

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
| `8201` | STT (`zh-TW`) | Custom FastAPI + `faster-whisper 1.2.1` + `ctranslate2 4.9.1` (`float16` on `sm_120`, `STT_MODEL_TTL=-1` resident; **replaced `speaches`**) | `POST /v1/audio/transcriptions`, `GET /v1/models`, `GET /healthz`; default model `MediaTek-Research/Breeze-ASR-25` (aliases `breeze-asr-25`, `whisper-1`; others `404`); `50 MB / 300 s`, single `_lock` (1 concurrent), `:8212` gated | **LIVE**; smoke-tested on two `<1 s` single-word clips (`"大雁塔"` passed; 0.8 s `"RiBen"` → `"Yay, died."`); full Mandarin / Baobao mic WER **not yet measured** |
| `8202` | Unified VLM + Text LLM | `llama.cpp b12888` native `sm_120a` + `llama-swap v278` (`Gemma 4 12B Q8_0 + mmproj Q8_0`, Apache-2.0) | `POST /v1/chat/completions`, `POST /v1/completions`, `GET /v1/models`, `GET /healthz`; model `gemma-4-12b-it` (alias `gemma-4-12b`); `-c 16384 -np 1 --jinja -fa on --reasoning-budget 0`, `ttl: 300`, `30 MB / 600 s`, streaming + `image_url` data URI | **LIVE**; `--jinja` + `--reasoning-budget 0` enabled, **OpenAI `tools`/`tool_calls` quality not yet measured** (test before production tool calling) |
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
- **CT 510 (`baoserver`, `192.168.50.12`) cannot connect directly to CT 508's `127.0.0.1` tunnel.**
- To enable CT 510 reachability, dispatch `wuyangadmin ★main` (`ses_028a24dd1ffebqDBwLsUYHW59p`) for one of:
  1. **Dedicated tunnel on CT 510 (recommended):** provision `baoserver-rainpc-tunnel.service` on CT 510 with its own least-privilege `permitopen` key (`127.0.0.1:8200–8209`), or
  2. **LAN-allowlisted HTTPS reverse proxy:** expose only to `192.168.50.12` (never raw `0.0.0.0`).

## 5. Authentication, Audio I/O & CT 510 Onboarding

- **Bearer auth:** Caddy enforces `Authorization: Bearer <token>` on `8200–8206` and strips the client token before forwarding to internal backends. Missing, invalid, or cross-service tokens return `HTTP 401 {"error":{"code":"unauthorized"}}` with `WWW-Authenticate: Bearer`. Per-service A/B rotatable tokens live on `rainpc:/srv/aiotcare/secrets/` (`0600 tunnel-user:tunnel-user`).
- **CT 510 (`baoserver`) two-step onboarding (non-secret):**
  1. **`wuyangadmin ★main` (`ses_028a24dd1ffebqDBwLsUYHW59p`):** provision a dedicated CT 510 loopback tunnel for required ports (e.g., `8200–8202`; **strictly never forward `8210–8213`**).
  2. **`llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`):** send `[BRNS-DISPATCH]` specifying ports (`:8200/:8201/:8202`), expected concurrency, and secret delivery path so `llmserver` adds dedicated revocable `baobao` token slots (`0600`) in `rainpc` Caddy instead of sharing `aiotcare` tokens. Store them on CT 510 under `/etc/baoserver/` (`0640 root:baoserver`, never in git).
- **STT (`:8201`) input & parameters:** `POST /v1/audio/transcriptions` (`multipart/form-data`). Server converts input via `ffmpeg -i <file> -ac 1 -ar 16000 -f f32le -` (`wav`/`ogg`/`mp3`/`m4a`/`flac`; decode failure returns `HTTP 415`) and runs `faster-whisper` with `beam_size=5`, `vad_filter=False`. Form fields: `file` (required), `model` (`MediaTek-Research/Breeze-ASR-25` default, aliases `breeze-asr-25`, `whisper-1`), `language` (default `"zh"`), `prompt` (`initial_prompt`), `temperature` (`0.0`), `response_format` (`"json"` | `"text"` | `"verbose_json"`, which includes `processing_s`).

## 6. Measured VRAM, Latency, Operational Limits & Relevance to `baoserver`

### Measured VRAM & Speed (`nvidia-smi` total `24,467 MiB`)
- **VRAM footprints:** idle `15 MiB` used / `23,974 MiB` free; STT-only resident (`STT_MODEL_TTL=-1`, current live state): **`4,001 MiB` used / `19,988 MiB` free**; STT + `Gemma 4 12B Q8_0` + `mmproj` (`16K ctx`): **`17,526 MiB` used / `6,463 MiB` free**; after `:8211` unload: `247 MiB` used / `23,742 MiB` free.
- **STT (`:8201`) latency:** always resident in VRAM (no cold start). Initial cold load + 0.9 s clip inference measured `1.56 s`; hot pure inference is not yet separately measured (inspectable via `verbose_json.processing_s`).
- **LLM (`:8202`) latency:** **cold start after 300 s idle ~`4 s`** (much faster than initial 10–30 s pre-deploy estimate); **hot prompt `296 tok/s`, generation `29.8 tok/s`**. A short voice reply (30–60 tokens) takes **~1–2 s hot** (inside 6 s) and **~5–6 s cold** (inside 12 s D-10 window).

### Operational Limits & Mitigated Pitfalls
- **VRAM arbiter (`:8212`, Caddy `forward_auth` on `:8201`/`:8202`):** allows already-loaded models directly; for cold load requires `live_free_mib - 1500 >= need_mib` (`15,000` LLM, `4,500` STT), otherwise returns `HTTP 503` + `Retry-After: 30` + `{"error":{"code":"vram_insufficient",...}}` (verified against external GPU load; prevents OOM). Callers must fail cleanly and report `503` without silent fallback.
- **Single-slot & multi-tenant contention:** `-np 1` single-slot queueing on `:8202` and single `_lock` on `:8201`, shared across `aiotcare` and `shared-user` legacy Ollama (`:11434`) on a multi-tenant host (`shared-user`, `tunnel-user-1`, `tunnel-user`).
- **Mitigated pitfalls:** Blackwell `sm_120` disables CTranslate2 INT8 (STT runs `float16` with `ctranslate2 4.9.1`); Ubuntu 26.04 cgroup v2 `daemon-reload` GPU drop is fixed via CDI (`nvidia-container-toolkit 1.20.2-1`).

### Implications for `baoserver`
- **STT (`:8201`, `Breeze-ASR-25`):** strong Taiwan Mandarin STT candidate once CT 510 gets a dedicated tunnel and `baobao` token; measure hot `processing_s` and Baobao mic Mandarin WER before switching from `sensevoice_local` or Vertex STT.
- **LLM (`:8202`, `Gemma 4 12B`):** directly compatible with `baoserver/agent/llm_direct.py` `api="openai"` (`/v1/chat/completions`, ~1–2 s hot / ~5–6 s cold); baoserver's D-2 async lifecycle (`「稍等」` + `「剛剛呢」` replay) covers any cold-start or `-np 1` queue overrun. OpenAI `tools`/`tool_calls` quality under `--reasoning-budget 0` must be tested before production tool calling.
- **TTS (`:8208` unavailable):** `:8208` is confirmed not deployed on `rainpc`, so Vertex AI `gemini-2.5-flash-preview-tts` via `cmsgw` Wave 1A remains the primary human-grade TTS path for `baoserver`.

## 7. Cross-Repo Ownership & Reference Index

| Repo / Role | Session ID | Owns |
|---|---|---|
| `aiotcare ★main` | `ses_e176b112effesIGBLa5TUei0DU` | Consumer & service requirements |
| `wuyangadmin ★main` | `ses_028a24dd1ffebqDBwLsUYHW59p` | `MANAGED_HOSTS.md`, host GPU runtime, CT SSH tunnels |
| `llmserver ★main` | `ses_e1828550cffet3TGECVheT49d6` | Microservice compose, verified endpoint contract, `baobao` Caddy token slots; live implementation at `rainpc:/srv/aiotcare/` (no standalone `rainpc` v1 contract doc in `llmserver/docs/` yet — `breeze_asr_api_guide_v1.2.docx` targets external non-Blackwell hosts and diverges from `rainpc`) |
