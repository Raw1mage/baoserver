# BAOBAO secondary-development project

This repository is the working area for read-only reconnaissance and future secondary development of the Android-based 小豹AI音箱.

## Current device access

- LAN address: `192.168.50.64`
- ADB endpoint: `192.168.50.64:9876`
- ADB state: reachable and authorized without authentication
- Shell identity: Android `shell` user, not root
- Inspection policy: read-only; no files, settings, packages, services, partitions, or boot state were changed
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

- [System reconnaissance and development analysis](docs/system-recon-and-dev-analysis.md)

The next safe milestone is a complete read-only backup plan and recovery-path test before any package removal, configuration change, remount, or partition write.
