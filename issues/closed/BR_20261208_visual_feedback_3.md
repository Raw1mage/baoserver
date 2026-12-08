---
id: BR_20261208_visual_feedback_3
title: "播放紀錄整張卡片要有收折的功能"
date: 2026-12-08
status: closed
closed_date: 2026-12-08
severity: medium
priority: P2
component: "#studio-history-root"
family: visual-feedback
source: web-visual-feedback-overlay
---

# BR_20261208: 播放紀錄整張卡片要有收折的功能

- **Status**: CLOSED (Fixed and verified via Node DOM E2E, Playwright CDP, and Python unittest suites)
- **Severity**: medium
- **Target Project**: `baobao` (`/home/user/projects/baobao`)
- **Reported URL**: `https://baoserver.example.com/portal/media#play-history`
- **Viewport / DPR**: `1256x1175` @ `dpr=1.2245222929936306` (scroll `0, 0`)
- **User Agent**: `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36`
- **Capture Engine**: `native-display-media` (warnings: none)

## Visual Overview

![Annotated Overview](assets/20261208_visual_feedback_3/overview.png)

## Annotated Regions

### #1 — 播放紀錄整張卡片要有收折的功能
- **Crop**: ![Region #1](assets/20261208_visual_feedback_3/crop-01.png)
- **Bounding Box (CSS px)**: `x=11, y=763, w=1237, h=412`
- **Selector**: `#studio-history-root` (`<div>` `#studio-history-root`)
- **Key Computed Styles**: `display: block; position: static; width: 1182px; height: 1565.77px; margin: 0px; padding: 0px; color: rgb(241, 245, 249); backgroundColor: rgba(0, 0, 0, 0); fontSize: 16px; fontFamily: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif; zIndex: auto; overflow: visible; opacity: 1; visibility: visible`
- **Text Snippet**: `播放紀錄 重新整理 加入目標： 希希歌單（2） ＋ 新建歌單… Namewee 黃明志【I Am A Cow 我是一隻牛】Ft.The Singing Choir 心音合唱團 (Official Music Video)（speaker · 2026-12-07T15:32:43Z） 試聽 加到播放清單 I Am A Cow 我是一隻牛 | Namewee 黃明志 2021 牛年 賀歲 新年歌 Chinese New Year Song | Piano Cover（speak`
- **Sanitized Snippet**:
  ```html
  <div id="studio-history-root">...</div>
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
- Added collapsible `#history-collapse-btn` (`aria-expanded`, `aria-controls="studio-history-body"`, `chevronUp`/`chevronDown` icons) in `#studio-history-root`'s `.card-head` with collapsed track-count title (`播放紀錄（N）`) and `#studio-history-body` visibility toggle in `baoserver/portal/static/playback_studio.js`, `baoserver/portal/static/portal_icons.js`, and `baoserver/portal/static/style_studio.css`.
- Persisted collapsed state across reloads in `localStorage` (`bao_history_collapsed_v1`, default expanded).
- Verified via `test_unified_header_dock_merged_queue_immediate_expand_and_collapsible_history_e2e` (`baoserver/tests/test_portal_playback_studio_js_e2e.py`) and `test_five_viewports_dual_theme_all_routes_and_overlays` (`baoserver/tests/test_portal_runbook_cdp.py`).
