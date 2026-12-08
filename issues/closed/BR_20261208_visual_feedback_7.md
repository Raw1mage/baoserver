---
id: BR_20261208_visual_feedback_7
title: "這一頁至少出現兩個地方選擇音箱。請統一，全部只要選一次。下拉選單放「小豹音箱管理」標題右邊。"
date: 2026-12-08
status: closed
closed_date: 2026-12-08
severity: medium
priority: P2
component: "#studio-device-select"
family: visual-feedback
source: web-visual-feedback-overlay
---

# BR_20261208: 這一頁至少出現兩個地方選擇音箱。請統一，全部只要選一次。下拉選單放「小豹音箱管理」標題右邊。

- **Status**: CLOSED (Fixed and verified via Node DOM E2E, Playwright CDP, and Python unittest suites)
- **Severity**: medium
- **Target Project**: `baobao` (`/home/user/projects/baobao`)
- **Reported URL**: `https://baoserver.example.com/portal/media#play-history`
- **Viewport / DPR**: `1256x1175` @ `dpr=1.2245222929936306` (scroll `0, 0`)
- **User Agent**: `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36`
- **Capture Engine**: `native-display-media` (warnings: none)

## Visual Overview

![Annotated Overview](assets/20261208_visual_feedback_7/overview.png)

## Annotated Regions

### #1 — 這一頁至少出現兩個地方選擇音箱。請統一，全部只要選一次。下拉選單放「小豹音箱管理」標題右邊。
- **Crop**: ![Region #1](assets/20261208_visual_feedback_7/crop-01.png)
- **Bounding Box (CSS px)**: `x=15, y=612, w=692, h=90`
- **Selector**: `#studio-device-select` (`<select>` `#studio-device-select`)
- **Key Computed Styles**: `display: inline-block; position: static; width: 680px; height: 43px; margin: 0px; padding: 9px 11px; color: rgb(241, 245, 249); backgroundColor: rgb(30, 44, 68); fontSize: 16px; fontFamily: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif; zIndex: auto; overflow: clip; opacity: 1; visibility: visible`
- **Text Snippet**: `Cecebao (000000000000001)`
- **Sanitized Snippet**:
  ```html
  <select id="studio-device-select">...</select>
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
- Placed the single global device selector `#dock-dev-select` directly to the right of `小豹音箱管理` in Row 1 `.portal-topbar` (`baoserver/portal/views_shell.py`, `baoserver/portal/static/global_playback_dock.js`), syncing `?devid=`, `localStorage`, `BaoGlobalDock.getActiveDevid()`, and `bao:device-changed`.
- Removed duplicate device selectors from `/portal/media` (`#studio-device-select` in `baoserver/portal/views_pages.py`, `baoserver/portal/media_prefs_routes.py`) and `/portal/alarms` (`baoserver/portal/alarms_page.py`, `baoserver/portal/web_app.py`), updating `playback_studio.js`, `media_prefs.js`, `media_channels.js`, `ytlite_curation.js`, `alarms_ctrl.js`, `box_alarms.js`, and `box_controls.js` to read `#dock-dev-select`.
- Verified via `test_unified_header_dock_merged_queue_immediate_expand_and_collapsible_history_e2e`, `test_tv3_tv5_global_dock_alarms_admin_info_js_e2e`, `test_flat_1_level_ia_ssr_and_css_split`, and `test_five_viewports_dual_theme_all_routes_and_overlays`.
