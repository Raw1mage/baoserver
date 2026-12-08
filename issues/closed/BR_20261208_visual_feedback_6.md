---
id: BR_20261208_visual_feedback_6
title: "老實說我覺得「音樂與歌單」的功能和「佇列與歌單快速」根本就是冗餘。應該去重合併成單一卡片。"
date: 2026-12-08
status: closed
closed_date: 2026-12-08
severity: medium
priority: P2
component: "#portal-main-region > main.container > div.media-page-head:nth-of-type(2)"
family: visual-feedback
source: web-visual-feedback-overlay
---

# BR_20261208: 老實說我覺得「音樂與歌單」的功能和「佇列與歌單快速」根本就是冗餘。應該去重合併成單一卡片。

- **Status**: CLOSED (Fixed and verified via Node DOM E2E, Playwright CDP, and Python unittest suites)
- **Severity**: medium
- **Target Project**: `baobao` (`/home/user/projects/baobao`)
- **Reported URL**: `https://baoserver.example.com/portal/media#play-history`
- **Viewport / DPR**: `1256x1175` @ `dpr=1.2245222929936306` (scroll `0, 0`)
- **User Agent**: `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36`
- **Capture Engine**: `native-display-media` (warnings: none)

## Visual Overview

![Annotated Overview](assets/20261208_visual_feedback_6/overview.png)

## Annotated Regions

### #1 — 老實說我覺得「音樂與歌單」的功能和「佇列與歌單快速」根本就是冗餘。應該去重合併成單一卡片。
- **Crop**: ![Region #1](assets/20261208_visual_feedback_6/crop-01.png)
- **Bounding Box (CSS px)**: `x=5, y=498, w=1251, h=268`
- **Selector**: `#portal-main-region > main.container > div.media-page-head:nth-of-type(2)` (`<div>` `.media-page-head`)
- **Key Computed Styles**: `display: block; position: static; width: 1216px; height: 127.109px; margin: 0px 0px 12px; padding: 0px; color: rgb(241, 245, 249); backgroundColor: rgba(0, 0, 0, 0); fontSize: 16px; fontFamily: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif; zIndex: auto; overflow: visible; opacity: 1; visibility: visible`
- **Text Snippet**: `音樂與歌單 管理播放清單、搜尋 YouTube 曲目／頻道、檢視播放紀錄與設定過濾規則（播放操控請使用頂部播放列）。 投放音箱 Cecebao (000000000000001)`
- **Sanitized Snippet**:
  ```html
  <div class="media-page-head">...</div>
  ```

## Captured Runtime Logs (Pre-Capture Ring Buffer, Redacted)

### Console Errors / Warnings (0)
- _None_

### Uncaught Page Errors / Rejections (2)
- `[error] 2026-12-08T01:03:31.391Z`: `ResizeObserver loop completed with undelivered notifications. (https://baoserver.example.com/portal/media#play-history:0:0)`
- `[error] 2026-12-08T01:03:51.882Z`: `ResizeObserver loop completed with undelivered notifications. (https://baoserver.example.com/portal/media#play-history:0:0)`

### Failed Network Requests (0)
- _None_

## Resolution
- Simplified `#global-playback-dock` into a slim single-row player (`baoserver/portal/static/global_playback_dock.js`, `baoserver/portal/views_shell.py`, `baoserver/portal/static/style_base.css`), removing the redundant expandable drawer, duplicate volume/mic controls, and duplicate quick-playlist card while keeping transport controls, `--` unknown volume readout, `#dock-bt-badge`, `#dock-mic-btn`, and `#dock-browser-audio-wrap`.
- Consolidated `/portal/media` (`baoserver/portal/views_pages.py`, `baoserver/portal/static/playback_studio.js`, `baoserver/portal/static/style_studio.css`) into a single `佇列與歌單` workspace combining speaker queue controls (`#studio-mode-btn`, `#studio-alarm-btn`, `#studio-clear-queue-btn`, live queue tracks) and playlist management, and removed the stale `（播放操控請使用頂部播放列）` note.
- Verified via `test_unified_header_dock_merged_queue_immediate_expand_and_collapsible_history_e2e`, `test_tv3_tv5_global_dock_alarms_admin_info_js_e2e`, `test_flat_1_level_ia_ssr_and_css_split`, and `test_frontend_m4_js_monotonic_reducer_badges_no_latches_and_vol_guard`.
