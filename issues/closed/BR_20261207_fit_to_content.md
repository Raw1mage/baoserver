---
id: BR_20261207_fit_to_content
title: "模式欄位的寬度要窄一點，fit to content"
date: 2026-12-07
status: closed
severity: medium
priority: P2
component: "#box-alarms-list > table.alarm-sheet"
family: visual-feedback
source: web-visual-feedback-overlay
---

# BR_20261207: 模式欄位的寬度要窄一點，fit to content

- **Status**: CLOSED (Fixed in `baoserver/portal/static/style_studio.css`; `.col-mode` tightened from `225px` to `101px` at `1043x1044`, verified in Chromium dark/light/mobile CDP and archived to `issues/closed/`)
- **Severity**: medium
- **Target Project**: `baobao` (`/home/user/projects/baobao`)
- **Reported URL**: `https://baoserver.example.com/portal/alarms?devid=000000000000001`
- **Viewport / DPR**: `1043x1044` @ `dpr=0.9990412272291467` (scroll `0, 0`)
- **User Agent**: `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36`
- **Capture Engine**: `native-display-media` (warnings: none)

## Visual Overview

![Annotated Overview](assets/20261207_fit_to_content/overview.png)

## Annotated Regions

### #1 — 模式欄位的寬度要窄一點，fit to content
- **Crop**: ![Region #1](assets/20261207_fit_to_content/crop-01.png)
- **Bounding Box (CSS px)**: `x=301, y=548, w=225, h=408`
- **Selector**: `#box-alarms-list > table.alarm-sheet` (`<table>` `.alarm-sheet`)
- **Key Computed Styles**: `display: table; position: static; width: 963px; height: 392.938px; margin: 0px; padding: 0px; color: rgb(241, 245, 249); backgroundColor: rgba(0, 0, 0, 0); fontSize: 14.08px; fontFamily: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif; zIndex: auto; overflow: visible; opacity: 1; visibility: visible`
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
