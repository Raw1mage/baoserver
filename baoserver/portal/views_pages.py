"""SSR HTML page body builders for login, dashboard, history, media, users, and ytlite (A62)."""
from __future__ import annotations

from typing import Any

from baoserver.portal.sessions import SessionContext
from baoserver.portal.views_shell import _esc

_FREE_NO_KEY_NOTICE = (
    '<div class="callout section-gap-sm">'
    "<strong>不用 API 金鑰也能馬上用：</strong>"
    "不用 API 金鑰也可直接使用音量、報時、藍牙、音樂控制、鬧鐘與免費本機語音；"
    "只有想開啟自由 AI 對話或使用雲端音色時，才需要貼上金鑰。"
    "</div>"
)

LOGIN_BODY_HTML = (
    '<main class="login-wrap"><div class="card">'
    "<h1>登入小豹音箱管理</h1>"
    '<p class="muted">輕鬆設定家裡的小豹音箱、鬧鐘、聲音風格與選配的 AI 對話。</p>'
    f"{_FREE_NO_KEY_NOTICE}"
    '<div id="login-status" class="status-banner hidden section-gap-sm"></div>'
    '<form id="login-form">'
    '<div class="field"><label for="username">帳號</label>'
    '<input id="username" name="username" type="text" autocomplete="username" required></div>'
    '<div class="field"><label for="password">密碼</label>'
    '<input id="password" name="password" type="password" autocomplete="current-password" required></div>'
    '<div class="actions"><button type="submit" class="btn btn-primary">登入</button>'
    '<a class="btn" href="/portal/register">使用邀請碼註冊</a></div>'
    "</form></div></main>"
)

REGISTER_BODY_HTML = (
    '<main class="login-wrap"><div class="card">'
    "<h1>加入小豹音箱管理</h1>"
    '<p class="muted">使用家庭管理員提供的邀請碼建立帳號，登入後即可配對與管理音箱。</p>'
    f"{_FREE_NO_KEY_NOTICE}"
    '<div id="register-status" class="status-banner hidden section-gap-sm"></div>'
    '<form id="register-form">'
    '<div class="field"><label for="invite_code">邀請碼</label>'
    '<input id="invite_code" name="invite_code" type="text" autocomplete="off" required placeholder="BAO-XXXX-XXXX-XXXX"></div>'
    '<div class="field"><label for="reg_username">帳號（3–64 位小寫英文、數字或 ._-）</label>'
    '<input id="reg_username" name="username" type="text" autocomplete="username" required></div>'
    '<div class="field"><label for="reg_password">密碼（至少 8 字元）</label>'
    '<input id="reg_password" name="password" type="password" autocomplete="new-password" required></div>'
    '<div class="field"><label for="reg_confirm">確認密碼</label>'
    '<input id="reg_confirm" name="confirm_password" type="password" autocomplete="new-password" required></div>'
    '<div class="actions"><button type="submit" class="btn btn-primary">建立帳號</button>'
    '<a class="btn" href="/portal/login">返回登入</a></div>'
    "</form></div></main>"
)


def device_select_html(*, select_id: str, devices: list[dict[str, Any]], selected_devid: str) -> str:
    opts = []
    for dev in devices:
        did = dev["devid"]
        label = f'{dev["nickname"]} ({did})' if dev.get("nickname") else did
        sel = " selected" if did == selected_devid else ""
        opts.append(f'<option value="{_esc(did)}"{sel}>{_esc(label)}</option>')
    if not opts:
        opts.append('<option value="">尚無已註冊裝置</option>')
    return f'<select id="{_esc(select_id)}">{"".join(opts)}</select>'


def render_dashboard_body_html(ctx: SessionContext) -> str:
    """Render dashboard onboarding & device grid (Owner Invites lives solely on /portal/users)."""
    del ctx
    return (
        '<main class="container">'
        "<h1>我的小豹音箱</h1>"
        '<div id="dashboard-status" class="status-banner hidden"></div>'
        '<section id="onboarding-card" class="card section-gap">'
        '<details id="onboarding-details" class="onboarding-details">'
        '<summary id="onboarding-summary" class="onboarding-summary">'
        '<span class="onboarding-summary-title">快速上手與配對音箱</span>'
        '<span class="muted onboarding-summary-sub">不需 API 金鑰就能用本機語音、音量、報時與鬧鐘；點擊展開配對或連線步驟。</span>'
        "</summary>"
        '<div class="onboarding-steps">'
        '<div class="onboarding-step">'
        '<div class="step-title"><strong>步驟 1｜選用方式</strong></div>'
        '<p class="muted">可直接使用「免費本機功能」（音量、報時、藍牙、音樂、鬧鐘與免費本機語音），或使用 1→2→3 AI 代理連線。</p>'
        '<div class="actions"><a class="btn btn-sm btn-primary" href="/portal/agents">AI 代理連線（MCP 推薦）</a>'
        '<a class="btn btn-sm" href="/portal/settings?section=ai">手動 API 設定</a></div>'
        "</div>"
        '<div class="onboarding-step" id="onboarding-step-pair">'
        '<div class="step-title"><strong>步驟 2｜配對音箱</strong></div>'
        '<p class="muted">對著未綁定的小豹音箱說「配對」，於 5 分鐘內在下方輸入音箱念出的 6 位數字配對碼。</p>'
        '<div id="pair-status" class="status-banner hidden"></div>'
        '<form id="pair-form" class="toolbar">'
        '<div class="field"><label for="pair_code">6 位數配對碼</label>'
        '<input id="pair_code" type="text" inputmode="numeric" maxlength="12" placeholder="123456" required></div>'
        '<button type="submit" class="btn btn-primary btn-sm">綁定音箱</button>'
        "</form>"
        "</div>"
        '<div class="onboarding-step">'
        '<div class="step-title"><strong>步驟 3｜測試音箱</strong></div>'
        '<p class="muted">確認音箱已連上線，按下按鈕就能立刻讓小豹開口打招呼。</p>'
        '<div class="field"><label for="onboarding-device-select">選擇要測試的音箱</label>'
        '<select id="onboarding-device-select"><option value="">尚未配對音箱</option></select></div>'
        '<div class="field"><label for="onboarding-speak-text">試聽問候語</label>'
        '<input id="onboarding-speak-text" type="text" maxlength="200" value="哈囉，我是小豹音箱，已經準備好為您服務！"></div>'
        '<div class="actions">'
        '<button type="button" id="onboarding-test-speak-btn" class="btn btn-primary btn-sm">🔊 讓音箱說一句話</button>'
        '<a id="onboarding-settings-link" class="btn btn-sm" href="/portal/settings">前往音箱設定與遙控</a>'
        "</div>"
        '<div id="onboarding-speak-status" class="status-banner hidden section-gap-sm"></div>'
        "</div>"
        '<div class="onboarding-step">'
        '<div class="step-title"><strong>步驟 4｜開啟 AI 對話（選配）</strong></div>'
        '<p class="muted">讓您的 OpenCode／Claude Code 透過 MCP 連接音箱，或於手動進階區貼上 Gemini／OpenAI 金鑰。</p>'
        '<div class="actions"><a class="btn btn-sm" href="/portal/agents">前往 AI 代理連線 →</a></div>'
        "</div>"
        "</div>"
        "</details>"
        "</section>"
        '<div class="device-grid-head section-gap">'
        "<h2>我的小豹音箱</h2>"
        '<button type="button" id="toggle-onboarding-pair-btn" class="btn btn-sm">＋ 配對另一台音箱</button>'
        "</div>"
        '<div id="device-grid" class="grid"></div>'
        "</main>"
    )


def render_history_body_html(*, select_html: str) -> str:
    return (
        '<main class="container">'
        "<h1>對話紀錄</h1>"
        '<div id="history-status" class="status-banner hidden"></div>'
        '<div class="card"><div class="toolbar">'
        f'<div class="field"><label for="history-device-select">裝置</label>{select_html}</div>'
        '<form id="history-search-form" class="actions">'
        '<input id="history-query" type="text" placeholder="搜尋關鍵字">'
        '<button type="submit" class="btn btn-primary">搜尋</button>'
        "</form>"
        '<button type="button" id="clear-history-btn" class="btn btn-danger">清除全部紀錄</button>'
        "</div>"
        '<div id="history-list"></div>'
        '<div class="actions">'
        '<button type="button" id="prev-page-btn" class="btn btn-sm">上一頁</button>'
        '<span id="page-info" class="muted"></span>'
        '<button type="button" id="next-page-btn" class="btn btn-sm">下一頁</button>'
        "</div></div></main>"
    )


def render_users_body_html() -> str:
    return (
        '<main class="container">'
        '<div id="users-status" class="status-banner hidden"></div>'
        '<section class="card">'
        '<div class="card-head">'
        '<div><h1>家庭成員與權限</h1>'
        '<p class="muted">產生邀請碼讓家人加入，設定每位成員是否可使用 YouTube 語音播放，或停用不再使用的帳號。</p></div>'
        '<div class="actions">'
        '<button type="button" id="users-refresh-btn" class="btn btn-sm">重新整理</button>'
        '<button type="button" id="users-create-invite-btn" class="btn btn-primary btn-sm">產生新邀請碼</button>'
        "</div></div>"
        '<div id="users-new-invite-box" class="callout hidden"></div>'
        '<div id="users-list" class="section-gap-sm"></div>'
        "</section>"
        '<section class="card">'
        "<h2>歷史邀請碼紀錄</h2>"
        '<div id="users-invites-list" class="section-gap-sm"></div>'
        "</section></main>"
    )


def render_media_body_html(
    ctx: SessionContext,
    *,
    select_html: str = "",
    active_section: str = "playlists",
) -> str:
    warn_html = ""
    if not ctx.ytlite_entitled and (ctx.role or "").strip().lower() != "owner":
        warn_html = (
            '<div class="status-banner err">'
            "您的帳號目前尚未開啟 YouTube 語音播放權限，您仍可先編輯播放清單與喜好規則；若需啟用請聯繫家庭管理員開啟「可使用 YouTube 播放」。"
            "</div>"
        )
    sec = active_section if active_section in ("playlists", "discover", "play-history", "prefs") else "playlists"
    cls_pl = "card card-compact" if sec == "playlists" else "card card-compact hidden"
    hid_pl = "" if sec == "playlists" else " hidden"
    cls_di = "card card-compact" if sec == "discover" else "card card-compact hidden"
    hid_di = "" if sec == "discover" else " hidden"
    cls_hi = "card card-compact" if sec == "play-history" else "card card-compact hidden"
    hid_hi = "" if sec == "play-history" else " hidden"
    cls_pr = "" if sec == "prefs" else " class=\"hidden\" hidden"
    dev_picker = f'<div class="field"><label for="studio-device-select">投放音箱</label>{select_html}</div>' if select_html else ""
    return (
        '<main class="container">'
        f"{warn_html}"
        '<div id="media-status" class="status-banner hidden"></div>'
        '<div class="media-page-head">'
        "<h1>Playback Studio · 播放清單與媒體探索</h1>"
        '<p class="muted">管理播放清單、搜尋 YouTube 曲目／頻道、檢視播放紀錄與設定過濾規則。</p>'
        f"{dev_picker}"
        "</div>"
        f'<section id="playlists" class="{cls_pl}"{hid_pl}><div id="studio-playlists-root"><h2>我的播放清單</h2></div></section>'
        f'<section id="discover" class="{cls_di}"{hid_di}><div id="studio-discover-root"><h2>探索與搜尋</h2></div></section>'
        f'<section id="play-history" class="{cls_hi}"{hid_hi}><div id="studio-history-root"><h2>播放紀錄</h2></div></section>'
        f'<div id="prefs"{cls_pr}>'
        '<section class="card card-compact">'
        '<div class="device-grid-head"><h2>常聽 YouTube 頻道</h2><div class="actions">'
        '<span class="muted media-head-hint">貼上網址／@名稱，或點右側搜尋</span>'
        '<button type="button" id="mc-open-search-btn" class="btn btn-sm btn-primary">搜尋 YouTube 頻道</button>'
        "</div></div>"
        '<form id="media-channel-form" class="media-inline-bar section-gap-sm">'
        '<input id="mc-input" type="text" placeholder="頻道網址或 @名稱（例：@taiwanbar）" aria-label="YouTube 頻道網址或名稱" required>'
        '<input id="mc-alias" class="media-alias-inp" type="text" placeholder="呼叫別名（可選，例：台灣吧）" aria-label="呼叫別名">'
        '<label class="media-inline-check"><input id="mc-pinned" type="checkbox"> 最愛</label>'
        '<button type="button" id="mc-preview-btn" class="btn btn-sm">檢查頻道</button>'
        '<button type="submit" id="mc-add-btn" class="btn btn-sm btn-primary">加入常聽頻道</button>'
        "</form>"
        '<div id="mc-inline-status" class="status-banner hidden section-gap-sm" role="status" aria-live="polite"></div>'
        '<div id="media-channels-list" class="section-gap-sm"></div>'
        '<div id="media-preview-box" class="section-gap-sm hidden"></div>'
        "</section>"
        '<section class="card card-compact">'
        '<div class="device-grid-head"><h2>個人喜好主題</h2>'
        '<span class="muted alarm-sheet-hint">直接在儲存格修改並離開或按 Enter 即自動儲存；最長秒數 0 代表不限</span></div>'
        '<form id="media-topic-form" class="alarm-create-form"></form>'
        '<div id="media-topics-list" class="alarm-sheet-wrap excel-sheet-wrap section-gap-sm">'
        '<table class="alarm-sheet excel-sheet topic-sheet"><thead><tr>'
        '<th class="col-pin">常用</th><th class="col-tname">主題名稱</th><th class="col-tquery">搜尋關鍵字</th>'
        '<th class="col-tdur">最短(秒)</th><th class="col-tdur">最長(秒)</th><th class="col-skip">略過直播</th><th class="col-act">操作</th>'
        '</tr></thead><tbody id="media-topics-tbody"></tbody>'
        '<tfoot><tr class="alarm-add-row">'
        '<td class="col-pin"><input id="mt-pinned" form="media-topic-form" class="alarm-cell-check" type="checkbox" aria-label="設為常用主題"></td>'
        '<td class="col-tname"><input id="mt-name" form="media-topic-form" class="alarm-cell-input" type="text" maxlength="60" placeholder="主題名稱（例：財經新聞）" aria-label="新增主題名稱" required></td>'
        '<td class="col-tquery"><input id="mt-query" form="media-topic-form" class="alarm-cell-input" type="text" maxlength="120" placeholder="搜尋關鍵字（例：台股 盤後）" aria-label="新增搜尋關鍵字" required></td>'
        '<td class="col-tdur"><input id="mt-min-dur" form="media-topic-form" class="alarm-cell-input alarm-cell-num" type="number" min="0" max="86400" value="0" aria-label="最短秒數"></td>'
        '<td class="col-tdur"><input id="mt-max-dur" form="media-topic-form" class="alarm-cell-input alarm-cell-num" type="number" min="0" max="86400" value="0" aria-label="最長秒數"></td>'
        '<td class="col-skip"><input id="mt-skip-live" form="media-topic-form" class="alarm-cell-check" type="checkbox" checked aria-label="略過直播影片"></td>'
        '<td class="col-act"><div class="alarm-cell-actions"><button id="mt-add-btn" form="media-topic-form" type="submit" class="btn btn-primary btn-sm">+ 新增</button></div></td>'
        "</tr></tfoot></table></div></section>"
        '<section class="card card-compact">'
        '<div class="device-grid-head"><h2>不想聽到的關鍵字或頻道</h2></div>'
        '<form id="media-block-form" class="media-inline-bar section-gap-sm">'
        '<select id="mb-type" aria-label="過濾方式"><option value="keyword">關鍵字（標題或頻道名）</option><option value="channel">頻道識別碼（UC…）</option></select>'
        '<input id="mb-pattern" type="text" placeholder="略過關鍵字或頻道 UC… ID" aria-label="想略過的關鍵字或頻道" required>'
        '<input id="mb-label" class="media-alias-inp" type="text" placeholder="備註（可選）" aria-label="備註">'
        '<button type="submit" class="btn btn-sm btn-primary">新增過濾規則</button>'
        "</form><div id=\"media-blocks-list\" class=\"section-gap-sm\"></div></section></div></main>"
    )


def render_ytlite_body_html() -> str:
    return (
        '<main class="container">'
        '<div id="ytlite-admin-warning" class="status-banner warn" role="alert">'
        "<strong>進階系統維護：</strong>此頁供機房部署與工程偵錯使用，一般家庭成員不需調整。</div>"
        '<div id="ytlite-status" class="status-banner hidden"></div>'
        '<section id="ytlite-curation-card" class="card"><div id="ytlite-curation-root"></div></section>'
        '<section class="card ytlite-health-card"><div class="card-head">'
        '<div><h1>媒體服務維護（ytlite 引擎）</h1>'
        '<p class="muted">系統層級 LAN 音訊服務、即時熱重載開關、金鑰管理與播放佇列監控（僅管理員可見）。</p></div>'
        '<div class="ytlite-quick-actions">'
        '<label class="toggle-pill"><input id="ytlite-enabled" type="checkbox"><span>啟用 ytlite 媒體</span></label>'
        '<button type="button" id="ytlite-save-btn" class="btn btn-primary">儲存並套用</button>'
        '<button type="button" id="ytlite-reset-btn" class="btn btn-warn">還原 TOML 預設</button>'
        '</div></div><div id="ytlite-health-banner" class="ytlite-metrics-grid"></div></section>'
        '<section class="card"><h2>連線、過濾與成員權限設定</h2><form id="ytlite-config-form"><div class="grid-2">'
        '<div class="field"><label for="yt-engine-mode">媒體引擎模式 (engine_mode)</label><select id="yt-engine-mode">'
        '<option value="standalone">standalone · 本機純 Python 核心 (yt-dlp + deno + Atom RSS，預設)</option>'
        '<option value="hybrid">hybrid · Standalone 優先，失敗備援 Invidious / CT 105</option>'
        '<option value="external_ytlite">external_ytlite · 轉發至 CT 105 ytlite 服務</option></select></div>'
        '<div class="field"><label for="yt-member-access">成員存取權限 (member_access)</label><select id="yt-member-access">'
        '<option value="owner_only">owner_only · 僅限管理員帳號裝置（預設嚴格隔離）</option>'
        '<option value="unified_membership">unified_membership · 統一會員資格與帳號停用檢查</option>'
        '<option value="all_users">all_users · 允許所有已註冊家庭成員使用</option></select></div>'
        '<div class="field"><label for="yt-base-url">CT 105 ytlite 備援位址 (base_url)</label><input id="yt-base-url" type="url" placeholder="http://192.168.50.41:1214"></div>'
        '<div class="field"><label for="yt-invidious-api-url">Invidious 備援 API 位址 (invidious_api_url，選填)</label><input id="yt-invidious-api-url" type="url" placeholder="http://192.168.50.41:3000"></div>'
        '<div class="field"><label for="yt-public-base-url">對音箱公開串流位址 (public_base_url)</label><input id="yt-public-base-url" type="url" placeholder="http://192.168.50.12" required></div>'
        '<div class="field"><label for="yt-deno-bin">Deno 執行檔路徑 (deno_bin)</label><input id="yt-deno-bin" type="text" placeholder="/usr/local/bin/deno"></div>'
        '<div class="field"><label for="yt-ytdlp-cache-ttl-s">yt-dlp 解析快取 TTL (秒, 60–86400)</label><input id="yt-ytdlp-cache-ttl-s" type="number" min="60" max="86400"></div>'
        '<div class="field"><label for="yt-rss-cache-ttl-s">Atom RSS 快取 TTL (秒, 30–86400)</label><input id="yt-rss-cache-ttl-s" type="number" min="30" max="86400"></div>'
        '<div class="field"><label for="yt-rss-timeout-s">Atom RSS 請求逾時 (秒, 1–30)</label><input id="yt-rss-timeout-s" type="number" step="0.5" min="1" max="30"></div>'
        '<div class="field"><label for="yt-timeout-s">串流請求逾時秒數 (timeout_s, 2–30)</label><input id="yt-timeout-s" type="number" step="0.5" min="2" max="30"></div>'
        '<div class="field"><label for="yt-search-limit">搜尋上限筆數 (search_limit, 1–20)</label><input id="yt-search-limit" type="number" min="1" max="20"></div>'
        '<div class="field"><label for="yt-queue-ttl-s">佇列與串流 Token 有效期 (秒, 300–86400)</label><input id="yt-queue-ttl-s" type="number" min="300" max="86400"></div>'
        '<div class="field"><label for="yt-min-duration-s">最短曲目秒數 (0=不限)</label><input id="yt-min-duration-s" type="number" min="0" max="86400"></div>'
        '<div class="field"><label for="yt-max-duration-s">最長曲目秒數 (0=不限)</label><input id="yt-max-duration-s" type="number" min="0" max="86400"></div>'
        '<div class="field"><label for="yt-probe-rpm">探測速率上限 (次/分鐘, 1–60)</label><input id="yt-probe-rpm" type="number" min="1" max="60"></div>'
        '<div class="field"><label for="yt-max-devices">佇列快取上限裝置數 (8–1024)</label><input id="yt-max-devices" type="number" min="8" max="1024"></div>'
        '<div class="field"><label for="yt-max-tokens">佇列 Token 上限數 (64–16384)</label><input id="yt-max-tokens" type="number" min="64" max="16384"></div>'
        "</div>"
        '<div class="checkbox-grid">'
        '<label><input id="yt-skip-live" type="checkbox"> 略過直播項目 (skip_live)</label>'
        '<label><input id="yt-auto-next-enabled" type="checkbox"> 啟用自動連播下一首 (auto_next)</label>'
        '<label><input id="yt-announce-track-title" type="checkbox"> 播放前播報曲名（預設關閉：靜默直接播放；勾選才簡短播報）</label>'
        '</div><p id="ytlite-override-note" class="muted section-gap-sm"></p></form></section>'
        '<section class="card"><h2>Service Bearer Token 安全管理（hybrid / external_ytlite 備援用）</h2>'
        '<div id="yt-token-status-box" class="token-status-box"></div>'
        '<div class="toolbar section-gap-sm"><div class="field"><label for="yt-token-input">設定新 Portal 加密覆寫金鑰（AES-256-GCM 儲存，不回傳明文）</label>'
        '<input id="yt-token-input" type="password" autocomplete="off" placeholder="輸入 CT 105 ytlite Bearer Token"></div>'
        '<button type="button" id="yt-token-save-btn" class="btn btn-primary">加密儲存金鑰</button>'
        '<button type="button" id="yt-token-revert-btn" class="btn">切回本機檔案模式</button></div></section>'
        '<section class="card"><h2>yt-dlp / Deno / Atom RSS 與串流即時探測</h2>'
        '<form id="ytlite-probe-form" class="toolbar">'
        '<div class="field"><label for="yt-probe-query">測試搜尋關鍵字</label><input id="yt-probe-query" type="text" value="理財達人秀"></div>'
        '<div class="field"><label for="yt-probe-rss-cid">測試頻道 RSS ID（選填 UC...）</label><input id="yt-probe-rss-cid" type="text" placeholder="選填 UC... 頻道 ID"></div>'
        '<label class="toggle-pill"><input id="yt-probe-check-stream" type="checkbox" checked><span>同時驗證 itag 140 HEAD 串流</span></label>'
        '<button type="submit" id="yt-probe-btn" class="btn btn-primary">執行即時探測</button></form>'
        '<div id="ytlite-probe-result" class="section-gap-sm"></div></section>'
        '<section class="card"><div class="card-head"><h2>音箱播放佇列與即時監控</h2><div class="actions">'
        '<button type="button" id="ytlite-refresh-status-btn" class="btn btn-sm">重新整理</button>'
        '<button type="button" id="ytlite-clear-all-btn" class="btn btn-sm btn-danger">清除全部佇列</button></div></div>'
        '<div id="ytlite-queues-list" class="section-gap-sm"></div></section>'
        '<section class="card"><h2>管理操作稽核紀錄</h2><div id="ytlite-audit-list" class="section-gap-sm"></div></section></main>'
    )


__all__ = [
    "LOGIN_BODY_HTML",
    "REGISTER_BODY_HTML",
    "device_select_html",
    "render_dashboard_body_html",
    "render_history_body_html",
    "render_media_body_html",
    "render_users_body_html",
    "render_ytlite_body_html",
]
