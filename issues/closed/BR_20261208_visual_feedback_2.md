---
id: BR_20261208_visual_feedback_2
title: "試聽和機上聽兩種播放鈕都要提供。加入播放清單的按鈕現在預設是加到固定的歌單。但是你有一個下拉選單讓人設定預設目標是哪個清單。「加到播放清單」「試"
date: 2026-12-08
status: closed
closed_date: 2026-12-08
severity: medium
priority: P2
component: "#studio-history-root"
family: visual-feedback
source: web-visual-feedback-overlay
---

# BR_20261208: 試聽和機上聽兩種播放鈕都要提供。加入播放清單的按鈕現在預設是加到固定的歌單。但是你有一個下拉選單讓人設定預設目標是哪個清單。「加到播放清單」「試

- **Status**: CLOSED (Fixed and verified via Node DOM E2E, Playwright CDP, and Python unittest suites)
- **Severity**: medium
- **Target Project**: `baobao` (`/home/user/projects/baobao`)
- **Reported URL**: `https://baoserver.example.com/portal/media#play-history`
- **Viewport / DPR**: `1535x1175` @ `dpr=0.9993485342019544` (scroll `0, 256`)
- **User Agent**: `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36`
- **Capture Engine**: `native-display-media` (warnings: none)

## Visual Overview

![Annotated Overview](assets/20261208_visual_feedback_2/overview.png)

## Annotated Regions

### #1 — 試聽和機上聽兩種播放鈕都要提供。加入播放清單的按鈕現在預設是加到固定的歌單。但是你有一個下拉選單讓人設定預設目標是哪個清單。「加到播放清單」「試聽」以及所有按鈕都不應該用文字標籤，只能用圖示表達。文字標籤用mouse over時才顯示。換句
- **Crop**: ![Region #1](assets/20261208_visual_feedback_2/crop-01.png)
- **Bounding Box (CSS px)**: `x=23, y=584, w=1492, h=587`
- **Selector**: `#studio-history-root` (`<div>` `#studio-history-root`)
- **Key Computed Styles**: `display: block; position: static; width: 1461px; height: 1362.84px; margin: 0px; padding: 0px; color: rgb(241, 245, 249); backgroundColor: rgba(0, 0, 0, 0); fontSize: 16px; fontFamily: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif; zIndex: auto; overflow: visible; opacity: 1; visibility: visible`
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
- Added three icon-only row action buttons (`headphones` for `網頁試聽`, `broadcast` for `機上播放（投放音箱）`, and `plus` for `加到《<targetName>》` / `建立並加到新播放清單`) inside `#studio-history-root` (`.history-row-actions`, `.btn-icon-only`, hover/focus tooltips via `attachTip()`, zero visible text labels) in `baoserver/portal/static/playback_studio.js`, `baoserver/portal/static/portal_icons.js`, `baoserver/portal/static/style_base.css`, and `baoserver/portal/static/style_studio.css`.
- Persisted `#history-target-playlist` selection in `localStorage` (`bao_history_target_playlist_v1`) so users can set and remember their preferred target playlist or create a new one inline.
- Verified via `test_history_add_to_playlist_e2e_multi_playlist_and_duplicate`, `test_history_add_to_playlist_edge_cases_zero_playlists_invalid_vid_and_error`, `test_m3_icons_tooltips_overflow_and_destructive_guards`, `test_five_viewports_dual_theme_all_routes_and_overlays`, and `test_portal_uxbr`.
