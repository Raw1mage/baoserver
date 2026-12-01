# `rainpc` AI Services & SSH Tunnel Topology

Status snapshot as of **2026-12-02**.
Source: `aiotcare ★main` (`ses_e176b112effesIGBLa5TUei0DU`, `wo=Q3-rainpc-services-tunnel`).
Policy: strictly non-secret reference — zero tokens, passwords, or private keys belong in this file.

## 1. Status Separation

| Scope | Owner / Work Order | State (2026-12-02) | Notes |
|---|---|---|---|
| Host GPU runtime + CT 508 SSH tunnel | `wuyangadmin ★main` (`wo_aiotcare_rainpc_infra_prep_20261202`) | **Verified live** | Bare-metal Docker CDI runtime and CT 508 systemd tunnel active |
| 6 core AI microservices (`:8200–:8206` behind Caddy) | `llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`, `wo_aiotcare_rainpc_v1_deploy_20261202`) | **Deployment in progress / Not yet measured** | Final measured VRAM, latency, and `[BRNS-DONE]` receipt pending |

## 2. Host Specifications (`rainpc`)

| Item | Specification |
|---|---|
| OS | Bare-metal Ubuntu 26.04.1 LTS |
| CPU | AMD Ryzen 7 9700X (8C / 16T) |
| RAM | 59 GiB total (~56 GiB free prior to v1 microservice deploy) |
| Storage | 1.5 TiB free SSD (`/srv/aiotcare`, `/srv/models`) |
| GPU | 1× NVIDIA RTX PRO 4000 Blackwell SFF (`24,467 MiB` VRAM, CUDA 13.2, `sm_120`) |
| Container runtime | Docker + `nvidia-container-toolkit 1.20.2-1` (`mode = "cdi"`, `default-runtime = "nvidia"`) |

## 3. Service & Port Table (`rainpc 127.0.0.1:8200–8213`)

All v1 services follow a strict **non-China** open-weights policy and sit behind Caddy on `127.0.0.1`.

| Port | Service | Stack / Model | Compute & API | v1 Status / Notes |
|---|---|---|---|---|
| `8200` | Gateway Health | Caddy health endpoint | CPU, `GET /healthz` | Deploying (v1) |
| `8201` | STT (`zh-TW`) | `MediaTek-Research/Breeze-ASR-25` (`speaches`, `float16` on Blackwell `sm_120`) | GPU (~5 GiB VRAM est.), OpenAI-compat `POST /v1/audio/transcriptions` | Deploying (v1) |
| `8202` | Unified VLM + Text LLM | `Gemma 4 12B Q8_0 + mmproj Q8_0` (Apache-2.0) via `llama.cpp` + `llama-swap` (`ttl: 300` idle unload) | GPU (~14.7 GiB VRAM on-demand est.), OpenAI-compat `POST /v1/chat/completions` | Deploying (v1); 10–30 s cold start after 300 s idle |
| `8203` | Embedding + Rerank | `intfloat/multilingual-e5-large` (or `ibm-granite/granite-embedding-278m-multilingual`) + `nvidia/llama-3.2-nv-rerankqa-1b-v2` | CPU, REST / OpenAI-compat | Deploying (v1) |
| `8204` | Document OCR / Layout | `IBM Docling` + `EasyOCR` (or `Tesseract`) only | CPU, REST | Deploying (v1) |
| `8205` | PII De-identification | `Microsoft Presidio` + `ckiplab/bert-base-chinese-ner` + TW regex | CPU, REST | Deploying (v1) |
| `8206` | VAD + Speaker Diarization | `Silero VAD` + `pyannote/speaker-diarization-3.1` | CPU, REST | Deploying (v1); `pyannote 3.1` gated on HF token, Silero deploys independently |
| `8207` | Image Generation | ComfyUI + FLUX.1-schnell | — | **DEFERRED / NOT DEPLOYED** in v1 |
| `8208` | TTS | — | — | **BLOCKED / NOT DEPLOYED** in v1 (non-China audit found zero open-weights `zh-TW` TTS models free of Mainland China lineage; BreezyVoice/Breeze2-VITS derive from CosyVoice/modelscope; Kokoro-82M/MeloTTS/F5-TTS/Chatterbox/XTTS-v2 failed audit) |
| `8209` | Phase-2 Taiwanese ASR | `Breeze-ASR-26` | — | **RESERVED / NOT DEPLOYED** in v1 |
| `8210–8213` | `rainpc`-internal only | `llama-swap` upstream, ops unload, `:8212` VRAM arbiter sidecar, `:8213` GPU metrics | Internal only | **NOT forwarded** |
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

## 5. Authentication & Audio I/O

- **Bearer auth:** every Caddy port `8200–8206` requires `Authorization: Bearer <token>` (unauthenticated requests return `HTTP 401`). Per-service A/B rotatable tokens live on `rainpc:/srv/aiotcare/secrets/` (`0600 tunnel-user:tunnel-user`).
- **Token provisioning for `baoserver`:** request dedicated client tokens from `llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`) after v1 deploy completes. Store them on CT 510 under `/etc/baoserver/` (`0640 root:baoserver`, never in git).
- **STT (`:8201`) input:** OpenAI-compatible `multipart/form-data` (`file`, `model`, `language`) to `POST /v1/audio/transcriptions`. Accepts `wav`, `mp3`, `webm`, `m4a`, and `ogg`; Whisper resamples input audio to 16 kHz mono.

## 6. Operational Limits, Pitfalls & Relevance to `baoserver`

### Operational Limits & Mitigated Pitfalls
- **24 GiB single-GPU ceiling:** ~5 GiB STT + ~14.7 GiB Gemma 4 12B leaves ~3.2 GiB VRAM headroom on a single 24,467 MiB card.
- **Idle unload / cold start:** `:8202` (`llama-swap`, `ttl: 300`) unloads Gemma 4 12B after 300 s idle, causing a **10–30 s cold start** on the next request.
- **VRAM arbiter (`:8212`):** returns `HTTP 503` instead of OOM under VRAM contention. Callers must fail cleanly and report `503` without silent fallback.
- **Multi-tenant host:** shared with `shared-user`, `tunnel-user-1`, and `tunnel-user`.
- **Mitigated pitfalls:** Blackwell `sm_120` disables CTranslate2 INT8 (STT must use `float16` with `ctranslate2>=4.9.1`); Ubuntu 26.04 cgroup v2 `daemon-reload` GPU drop is fixed via CDI (`nvidia-container-toolkit 1.20.2-1`).

### Implications for `baoserver`
- **STT (`:8201`, `Breeze-ASR-25`):** strong Taiwan Mandarin STT candidate once `llmserver` completes deployment and CT 510 receives a dedicated tunnel and client token.
- **LLM (`:8202`, `Gemma 4 12B`):** directly compatible with `baoserver/agent/llm_direct.py` `api="openai"` (`/v1/chat/completions`), and baoserver's D-2 async lifecycle (`「稍等」` + `「剛剛呢」` replay) naturally absorbs the 10–30 s cold-start window after 300 s idle.
- **TTS (`:8208` unavailable):** `:8208` is blocked/not deployed on `rainpc`, so Vertex AI `gemini-2.5-flash-preview-tts` via `cmsgw` Wave 1A remains the primary human-grade TTS path for `baoserver`.

## 7. Cross-Repo Ownership & Reference Index

| Repo / Role | Session ID | Owns |
|---|---|---|
| `aiotcare ★main` | `ses_e176b112effesIGBLa5TUei0DU` | Consumer & service requirements |
| `wuyangadmin ★main` | `ses_028a24dd1ffebqDBwLsUYHW59p` | `MANAGED_HOSTS.md`, host GPU runtime, CT SSH tunnels |
| `llmserver ★main` | `ses_e1828550cffet3TGECVheT49d6` | Microservice compose, verified endpoint contract, measured VRAM/latency, `docs/guides/breeze-asr-api/breeze_asr_api_guide_v1.2.docx` |
