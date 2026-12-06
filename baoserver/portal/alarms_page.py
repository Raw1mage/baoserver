"""SSR HTML body builder for /portal/alarms (alarms, countdown timers & DND schedule ONLY)."""
from __future__ import annotations

from baoserver.portal.views_shell import svg_icon


def render_alarms_body_html(*, select_html: str) -> str:
    """Render purified alarms, timers & DND workspace with zero duplicate playback controls."""
    alarm_ic = svg_icon(("M12 22a8 8 0 1 0 0-16 8 8 0 0 0 0 16z", "M12 10v4l2.5 1.5", "M5 3L2 6", "M19 3l3 3"), 18)
    save_ic = svg_icon(("M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z", "M17 21v-8H7v8", "M7 3v5h8"), 16)
    return (
        '<main class="container">'
        "<h1>鬧鐘與排程</h1>"
        '<div id="alarms-status" class="status-banner hidden"></div>'
        '<section class="card card-compact">'
        f'<div class="field"><label for="device-select">選擇音箱</label>{select_html}</div>'
        "</section>"
        '<section id="panel-mqtt" class="card">'
        f'<h2 class="icon-heading">{alarm_ic}<span>鬧鐘與勿擾</span></h2>'
        '<section id="box-alarms-timers-card">'
        "<h3>鬧鐘與倒數計時器</h3>"
        '<div id="box-controls-status" class="status-banner hidden"></div>'
        '<div id="box-alarms-panel"></div>'
        '<div id="box-timers-panel" class="section-gap-sm"></div>'
        "</section>"
        '<fieldset class="field section-gap"><legend>勿擾時段（休息時間自動小聲或靜音通知）</legend>'
        '<div class="checkbox-row"><input id="dnd_enabled" form="settings-form" type="checkbox"><label for="dnd_enabled">開啟勿擾時段</label></div>'
        '<div class="actions"><input id="dnd_start_hhmm" form="settings-form" type="text" value="23:00" placeholder="23:00">'
        '<input id="dnd_end_hhmm" form="settings-form" type="text" value="07:00" placeholder="07:00"></div>'
        '<p id="dnd-sync-hint" class="muted section-gap-sm">音箱在線時儲存將立即同步；離線時會先記下來，等上線後套用。</p>'
        "</fieldset></section>"
        '<form id="settings-form" class="settings-save-bar" novalidate>'
        '<span id="settings-dirty-hint" class="muted hidden">有尚未儲存的勿擾時段變更（按下儲存後立即套用到這台音箱）。</span>'
        '<div id="box-settings-actions" class="actions hidden" hidden>'
        f'<button type="submit" id="box-settings-save-btn" class="btn btn-primary">{save_ic}<span>儲存此音箱設定</span></button>'
        '<button type="button" id="box-settings-cancel-btn" class="btn">取消</button>'
        "</div></form></main>"
    )


__all__ = ["render_alarms_body_html"]
