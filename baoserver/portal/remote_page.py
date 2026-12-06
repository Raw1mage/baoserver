"""SSR HTML body builder for /portal/remote (daily remote control, deck, alarms, timers & DND)."""
from __future__ import annotations


def render_remote_body_html(*, select_html: str) -> str:
    """Render everyday user remote control & scheduling workspace without system/diagnostic clutter."""
    return (
        '<main class="container">'
        "<h1>遙控與鬧鐘</h1>"
        '<div id="remote-status" class="status-banner hidden"></div>'
        '<section class="card card-compact">'
        f'<div class="field"><label for="device-select">選擇音箱</label>{select_html}</div>'
        "</section>"
        '<section id="box-mqtt-remote-card" class="card card-compact">'
        '<div class="card-head"><h2>遠端遙控音箱 &amp; 播放遙控台</h2><div class="actions">'
        '<span id="mqtt-online-badge" class="badge badge-off">尚未上線</span>'
        '<button type="button" id="mqtt-refresh-btn" class="btn btn-sm">重新檢查連線</button>'
        "</div></div>"
        '<div id="mqtt-remote-status" class="status-banner hidden"></div>'
        '<div id="mqtt-offline-notice" class="causal-notice">'
        "<span>音箱目前離線，上線後即可遙控音量、播放與廣播。下方鬧鐘與勿擾仍可編輯並儲存。</span>"
        "</div>"
        '<div id="mqtt-remote-panel" class="section-gap-sm hidden"></div>'
        '<div id="box-playback-deck" class="section-gap-sm"></div>'
        "</section>"
        '<section id="panel-mqtt" class="card">'
        "<h2>⏰ 鬧鐘與勿擾</h2>"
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
        '<button type="submit" id="box-settings-save-btn" class="btn btn-primary">💾 儲存此音箱設定</button>'
        '<button type="button" id="box-settings-cancel-btn" class="btn">取消</button>'
        "</div></form></main>"
    )


__all__ = ["render_remote_body_html"]
