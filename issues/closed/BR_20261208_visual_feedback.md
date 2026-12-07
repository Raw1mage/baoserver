---
id: BR_20261208_visual_feedback
title: "在播放紀錄中每一首曲的右邊新增「加到播放清單」的按鈕。"
date: 2026-12-08
status: closed
closed_date: 2026-12-08
severity: medium
priority: P2
component: "#studio-history-root"
family: visual-feedback
source: web-visual-feedback-overlay
---

# BR_20261208: 在播放紀錄中每一首曲的右邊新增「加到播放清單」的按鈕。

- **Status**: CLOSED (Fixed and verified via Node DOM E2E + Python unittest suites)
- **Severity**: medium
- **Target Project**: `baobao` (`/home/user/projects/baobao`)
- **Reported URL**: `https://baoserver.example.com/portal/media#play-history`
- **Viewport / DPR**: `1444x1270` @ `dpr=1` (scroll `0, 0`)
- **User Agent**: `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36`
- **Capture Engine**: `native-display-media` (warnings: none)

## Visual Overview

![Annotated Overview](assets/20261208_visual_feedback/overview.png)

## Annotated Regions

### #1 — 在播放紀錄中每一首曲的右邊新增「加到播放清單」的按鈕。
- **Crop**: ![Region #1](assets/20261208_visual_feedback/crop-01.png)
- **Bounding Box (CSS px)**: `x=21, y=339, w=1417, h=922`
- **Selector**: `#studio-history-root` (`<div>` `#studio-history-root`)
- **Key Computed Styles**: `display: block; position: static; width: 1370px; height: 1308.84px; margin: 0px; padding: 0px; color: rgb(241, 245, 249); backgroundColor: rgba(0, 0, 0, 0); fontSize: 16px; fontFamily: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif; zIndex: auto; overflow: visible; opacity: 1; visibility: visible`
- **Text Snippet**: `播放紀錄 重新整理 Namewee 黃明志【I Am A Cow 我是一隻牛】Ft.The Singing Choir 心音合唱團 (Official Music Video)（speaker · 2026-12-07T15:32:43Z） 試聽 I Am A Cow 我是一隻牛 | Namewee 黃明志 2021 牛年 賀歲 新年歌 Chinese New Year Song | Piano Cover（speaker · 2026-12-07T15:32:31Z） 試聽`
- **Sanitized Snippet**:
  ```html
  <div id="studio-history-root">...</div>
  ```

## Captured Runtime Logs (Pre-Capture Ring Buffer, Redacted)

### Console Errors / Warnings (0)
- _None_

### Failed Network Requests (0)
- _None_

## Resolution
- Added a target playlist selector bar (`#history-target-playlist`, inline `#history-new-pl-name` + `#history-new-pl-btn` creation when empty or `＋ 新建歌單…` is selected) inside `#studio-history-root` in `baoserver/portal/static/playback_studio.js`.
- Added a right-side 「加到播放清單」 action button alongside `試聽` on every `#studio-history-root` track row (`.actions.history-row-actions`, `.history-track-title` flex wrapping in `baoserver/portal/static/style_studio.css`), supporting `POST /api/portal/playlists/{pid}/items`, duplicate/error feedback banners, `reloadPlaylists()` sync, and disabled state for invalid/missing `video_id`.
- Added Node DOM E2E coverage (`test_history_add_to_playlist_e2e_multi_playlist_and_duplicate` and `test_history_add_to_playlist_edge_cases_zero_playlists_invalid_vid_and_error`) in `baoserver/tests/test_portal_playback_studio_js_e2e.py`.
