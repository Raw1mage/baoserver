---
id: BR_20261207_table_fit_to_width
title: "這個Table為什麼內部出現捲軸？而且被強制鎖在fit to width？很矛盾。還有我不是說了播放鍵要分成網頁播放和機臺播放兩種，不要混在一顆"
date: 2026-12-07
status: closed
closed_date: 2026-12-08
severity: medium
priority: P2
component: "#box-alarms-list > table.alarm-sheet"
family: visual-feedback
source: web-visual-feedback-overlay
---

# BR_20261207: 這個Table為什麼內部出現捲軸？而且被強制鎖在fit to width？很矛盾。還有我不是說了播放鍵要分成網頁播放和機臺播放兩種，不要混在一顆

- **Status**: CLOSED (Fixed and verified via unit + Playwright/Node E2E tests)
- **Severity**: medium
- **Target Project**: `baobao` (`/home/user/projects/baobao`)
- **Reported URL**: `https://baoserver.example.com/portal/alarms?devid=000000000000001`
- **Viewport / DPR**: `1415x1270` @ `dpr=0.9992932862190813` (scroll `0, 0`)
- **User Agent**: `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36`
- **Capture Engine**: `native-display-media` (warnings: none)

## Visual Overview

![Annotated Overview](assets/20261207_table_fit_to_width/overview.png)

## Annotated Regions

### #1 — 這個Table為什麼內部出現捲軸？而且被強制鎖在fit to width？很矛盾。還有我不是說了播放鍵要分成網頁播放和機臺播放兩種，不要混在一顆按鈕上。
- **Crop**: ![Region #1](assets/20261207_table_fit_to_width/crop-01.png)
- **Bounding Box (CSS px)**: `x=24, y=523, w=1365, h=451`
- **Selector**: `#box-alarms-list > table.alarm-sheet` (`<table>` `.alarm-sheet`)
- **Key Computed Styles**: `display: table; position: static; width: 1335px; height: 392.938px; margin: 0px; padding: 0px; color: rgb(241, 245, 249); backgroundColor: rgba(0, 0, 0, 0); fontSize: 14.08px; fontFamily: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif; zIndex: auto; overflow: visible; opacity: 1; visibility: visible`
- **Text Snippet**: `啟用 時間 重複 模式 鬧鈴型態 鈴聲 / 廣播內容 操作 00 01 02 03 04 05 06 07 08 09 10 11 12 13 14 15 16 17 18 19 20 21 22 23 : 00 01 02 03 04 05 06 07 08 09 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30 31 32 33 34 35 36 37 38 39 40 41 42 43 44 4`
- **Sanitized Snippet**:
  ```html
  <table class="alarm-sheet">...</table>
  ```

## Captured Runtime Logs (Pre-Capture Ring Buffer, Redacted)

### Console Errors / Warnings (0)
- _None_

### Failed Network Requests (0)
- _None_

## Resolution
- Removed desktop horizontal overflow on `#box-alarms-list > table.alarm-sheet` in `style_studio.css` so desktop viewports fit `width: 100%` without an inner horizontal scrollbar (preserving mobile horizontal scroll fallback).
- Split single preview play control in `box_alarms.js` / `box_controls_routes.py` / `web_app.py` into explicit 「網頁播放」 (`data-preview-target="browser"`) and 「機臺播放」 (`data-preview-target="speaker"`) buttons.
