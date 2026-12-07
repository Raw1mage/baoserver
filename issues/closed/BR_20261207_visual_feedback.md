---
id: BR_20261207_visual_feedback
title: "查一下為什麼投放後沒有聽到？"
date: 2026-12-07
status: closed
closed_date: 2026-12-08
severity: medium
priority: P2
component: "#global-playback-dock > div.dock-compact-row:nth-of-type(1)"
family: visual-feedback
source: web-visual-feedback-overlay
---

# BR_20261207: 查一下為什麼投放後沒有聽到？

- **Status**: CLOSED (Fixed and verified via unit + HTTP/1.1 Range + Node E2E tests)
- **Severity**: medium
- **Target Project**: `baobao` (`/home/user/projects/baobao`)
- **Reported URL**: `https://baoserver.example.com/portal/media#playlists`
- **Viewport / DPR**: `1415x1270` @ `dpr=0.9992932862190813` (scroll `0, 0`)
- **User Agent**: `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36`
- **Capture Engine**: `native-display-media` (warnings: none)

## Visual Overview

![Annotated Overview](assets/20261207_visual_feedback/overview.png)

## Annotated Regions

### #1 — 查一下為什麼投放後沒有聽到？
- **Crop**: ![Region #1](assets/20261207_visual_feedback/crop-01.png)
- **Bounding Box (CSS px)**: `x=7, y=0, w=1403, h=174`
- **Selector**: `#global-playback-dock > div.dock-compact-row:nth-of-type(1)` (`<div>` `.dock-compact-row`)
- **Key Computed Styles**: `display: flex; position: static; width: 1415px; height: 54px; margin: 0px; padding: 4px 12px; color: rgb(241, 245, 249); backgroundColor: rgba(0, 0, 0, 0); fontSize: 16px; fontFamily: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif; zIndex: auto; overflow: clip visible; opacity: 1; visibility: visible`
- **Text Snippet**: `Cecebao 播放中 · Namewee 黃明志【I Am A Cow 我是一隻牛】Ft.The Singing Choir 心音合唱團 (Official Music Video) 50% 展開`
- **Sanitized Snippet**:
  ```html
  <div class="dock-compact-row">...</div>
  ```

## Captured Runtime Logs (Pre-Capture Ring Buffer, Redacted)

### Console Errors / Warnings (0)
- _None_

### Failed Network Requests (0)
- _None_

## Resolution
- Fixed `file_range._header_get` (and `range_proxy.py` `_header_get` usage) to support `http.client.HTTPMessage` / `Mapping`, restoring HTTP `206 Partial Content` on live HTTP/1.1 `Range` requests.
- Auto-cleared stale `#media-status` speaker-cast banner in `playback_studio.js` on `bao:playback-updated` / `bao:device-telemetry` when playback stops or advances to another track.
- Replaced hardcoded `50%` unknown volume fallback with `--` in `global_playback_dock.js` and `box_controls.js`.
- Propagated `bluetooth_status` (`bluetooth_connected`) from `BoxStatus` / `BizInverseControl.reportStatus` through `nlu_transport.py`, `mqtt_store.py`, `runtime.py`, and `mqtt_routes.py`, and rendered `#dock-bt-badge` (`BT`) in `global_playback_dock.js`.
