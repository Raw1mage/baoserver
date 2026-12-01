# BAOBAO secondary-development project

This repository is the working area for read-only reconnaissance and future secondary development of the Android-based 小豹AI音箱.

## Current device access

- LAN address: `192.168.50.64`
- ADB endpoint: `192.168.50.64:9876`
- ADB state: reachable and authorized without authentication
- Shell identity: Android `shell` user, not root
- Inspection policy: read-only by default; every approved device change (hosts redirect, replica CA, `/data` backups) and its revert is listed in [docs/device-access.md](docs/device-access.md)
- ADB client: Windows platform-tools `37.0.1`, invoked from WSL

## Quick-reference specifications

| Item | Measured value |
| --- | --- |
| SoC | Rockchip RK3229, 4 ARMv7 CPU cores |
| Android | 5.1.1, API 22, userdebug build |
| Kernel | Linux 3.10.0, build dated 2018-11-21 |
| RAM | 502,212 kB total, approximately 490 MiB |
| Swap | 64 MiB zram |
| Flash | 3,866,624 KiB eMMC block device, approximately 3.69 GiB |
| Data partition | 988 MiB, 724 MiB free at inspection time |
| Internal media partition | 1.2 GiB, 1.1 GiB free at inspection time |
| Audio | NTP8824 playback and capture, HDMI playback |
| Bluetooth | Enabled; A2DP sink, AVRCP, headset, PAN, HID and GATT profiles present |

## Documentation

- [Architecture: device, network path, LAN cloud replica, test harness, roadmap](docs/architecture.md)
- [Device access procedure and mutation ledger (with revert steps)](docs/device-access.md)
- [Reverse-engineering knowledge base](docs/reverse-engineering/README.md)
  - [Cloud endpoint inventory](docs/reverse-engineering/endpoint-inventory.md)
  - [Auth, signs and device registration](docs/reverse-engineering/auth-and-registration.md)
  - [h2asr streaming ASR](docs/reverse-engineering/h2asr.md)
  - [NLU intent dispatch](docs/reverse-engineering/nlu-intent-dispatch.md)
  - [h2tts and the Kratos Opus contract](docs/reverse-engineering/h2tts-kratos-opus.md)
  - [Known pitfalls](docs/reverse-engineering/pitfalls.md)
- [Cloud dependency map (recon 5.1, Chinese)](docs/cloud-dependency-map.md)
- [System reconnaissance and development analysis](docs/system-recon-and-dev-analysis.md)

Current state (2026-12-01): the real speaker talks to the LAN replica in `server/replica/`. A voice command changes the volume and gets a spoken reply from local TTS. Next come real local ASR, an LLM agent for free conversation, and skills; see [docs/architecture.md](docs/architecture.md) §7.
