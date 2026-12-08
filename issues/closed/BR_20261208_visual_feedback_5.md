---
id: BR_20261208_visual_feedback_5
title: "文字廣播功能獨立於歌單卡片之外，上移到小豹音箱管理的第一行。"
date: 2026-12-08
status: closed
closed_date: 2026-12-08
severity: medium
priority: P2
component: "#dock-tts-input"
family: visual-feedback
source: web-visual-feedback-overlay
---

# BR_20261208: 文字廣播功能獨立於歌單卡片之外，上移到小豹音箱管理的第一行。

- **Status**: CLOSED (Fixed and verified via Node DOM E2E, Playwright CDP, and Python unittest suites)
- **Severity**: medium
- **Target Project**: `baobao` (`/home/user/projects/baobao`)
- **Reported URL**: `https://baoserver.example.com/portal/media#play-history`
- **Viewport / DPR**: `1256x1175` @ `dpr=1.2245222929936306` (scroll `0, 0`)
- **User Agent**: `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36`
- **Capture Engine**: `native-display-media` (warnings: none)

## Visual Overview

![Annotated Overview](assets/20261208_visual_feedback_5/overview.png)

## Annotated Regions

### #1 — 文字廣播功能獨立於歌單卡片之外，上移到小豹音箱管理的第一行。
- **Crop**: ![Region #1](assets/20261208_visual_feedback_5/crop-01.png)
- **Bounding Box (CSS px)**: `x=4, y=407, w=1249, h=78`
- **Selector**: `#dock-tts-input` (`<input>` `#dock-tts-input` `.tts-broadcast-input`)
- **Key Computed Styles**: `display: block; position: static; width: 1105.59px; height: 44px; margin: 0px; padding: 9px 11px; color: rgb(241, 245, 249); backgroundColor: rgb(30, 44, 68); fontSize: 14.72px; fontFamily: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif; zIndex: auto; overflow: clip; opacity: 1; visibility: visible`
- **Sanitized Snippet**:
  ```html
  <input class="tts-broadcast-input" id="dock-tts-input" type="text" maxlength="200" placeholder="文字廣播（例如：吃晚餐囉）" aria-label="文字廣播內容"></input>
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
- Moved `#dock-tts-form` (`#dock-tts-input` + `#dock-tts-send`) out of the expandable dock drawer up into Row 1 `.portal-topbar` (`baoserver/portal/views_shell.py`, `baoserver/portal/static/global_playback_dock.js`, `baoserver/portal/static/style_base.css`) so Text Broadcast is always visible across authenticated Portal pages (single-row desktop, clean flex-wrap on mobile `< 768px`).
- Verified via `test_tv3_tv5_global_dock_alarms_admin_info_js_e2e` (`baoserver/tests/test_portal_audience_ia.py`), `test_unified_header_dock_merged_queue_immediate_expand_and_collapsible_history_e2e` (`baoserver/tests/test_portal_playback_studio_js_e2e.py`), `test_five_viewports_dual_theme_all_routes_and_overlays` (`baoserver/tests/test_portal_runbook_cdp.py`), and `test_portal_uxbr`.
