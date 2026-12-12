# BAOBAO secondary-development project: recon notes

This file holds the original English README of the repository. It describes the read-only reconnaissance of the Android-based 小豹AI音箱 that the project started from. The Chinese project overview is now in the [root README](../README.md).

## Device access

- LAN address: `<speaker-lan-ip>`
- ADB endpoint: `<speaker-lan-ip>:9876`
- ADB state: reachable and authorized without authentication
- Shell identity: Android `shell` user, not root
- Inspection policy: read-only by default; every approved device change (hosts redirect, replica CA, `/data` backups) and its revert is listed in [device-access.md](device-access.md)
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

- [Architecture: device, network path, LAN cloud replica, test harness, roadmap](architecture.md)
- [Device access procedure and mutation ledger (with revert steps)](device-access.md)
- [Cloud dependency map (recon 5.1, Chinese)](cloud-dependency-map.md)
- [System reconnaissance and development analysis](system-recon-and-dev-analysis.md)

State as of 2026-12-01: the real speaker talks to the LAN replica in `server/replica/`. A voice command changes the volume and gets a spoken reply from local TTS. Next come real local ASR, an LLM agent for free conversation, and skills; see [architecture.md](architecture.md) §7.
