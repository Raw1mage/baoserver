---
id: BR_20261208_visual_feedback_4
title: "選擇歌單的下拉選單，選了之後，必須要馬上展開曲目。不是讓人按了播放鍵才看到有哪些曲目。"
date: 2026-12-08
status: closed
closed_date: 2026-12-08
severity: medium
priority: P2
component: "#dock-queue-list"
family: visual-feedback
source: web-visual-feedback-overlay
---

# BR_20261208: 選擇歌單的下拉選單，選了之後，必須要馬上展開曲目。不是讓人按了播放鍵才看到有哪些曲目。

- **Status**: CLOSED (Fixed and verified via Node DOM E2E, Playwright CDP, and Python unittest suites)
- **Severity**: medium
- **Target Project**: `baobao` (`/home/user/projects/baobao`)
- **Reported URL**: `https://baoserver.example.com/portal/media#play-history`
- **Viewport / DPR**: `1256x1175` @ `dpr=1.2245222929936306` (scroll `0, 0`)
- **User Agent**: `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36`
- **Capture Engine**: `native-display-media` (warnings: none)

## Visual Overview

![Annotated Overview](assets/20261208_visual_feedback_4/overview.png)

## Annotated Regions

### #1 — 選擇歌單的下拉選單，選了之後，必須要馬上展開曲目。不是讓人按了播放鍵才看到有哪些曲目。
- **Crop**: ![Region #1](assets/20261208_visual_feedback_4/crop-01.png)
- **Bounding Box (CSS px)**: `x=5, y=172, w=1244, h=250`
- **Selector**: `#dock-queue-list` (`<div>` `#dock-queue-list` `.dock-queue-list`)
- **Key Computed Styles**: `display: flex; position: static; width: 1210px; height: 118.781px; margin: 0px; padding: 0px; color: rgb(241, 245, 249); backgroundColor: rgba(0, 0, 0, 0); fontSize: 16px; fontFamily: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif; zIndex: auto; overflow: auto; opacity: 1; visibility: visible`
- **Text Snippet**: `播放中 · I Am A Cow 我是一隻牛 | Namewee 黃明志 2021 牛年 賀歲 新年歌 Chinese New Year Song | Piano Cover 播放中 移除 2. Namewee 黃明志【I Am A Cow 我是一隻牛】Ft.The Singing Choir 心音合唱團 (Official Music Video) 播放 移除`
- **Sanitized Snippet**:
  ```html
  <div class="dock-queue-list" id="dock-queue-list">...</div>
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
- Replaced the split playlist sidebar with a unified `#studio-playlist-select` dropdown inside `#studio-playlists-root` (`baoserver/portal/static/playback_studio.js`) that immediately fetches `/api/portal/playlists/<id>` and renders all tracks into `#studio-playlist-tracks` on `change` without requiring Play/Cast and without triggering speaker audio.
- Verified via `test_unified_header_dock_merged_queue_immediate_expand_and_collapsible_history_e2e` (`baoserver/tests/test_portal_playback_studio_js_e2e.py`).
