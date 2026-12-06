"""Owner-only SSR HTML body builder for /portal/admin (家庭成員 / 媒體引擎設定 tabs)."""
from __future__ import annotations


def render_admin_body_html(*, section: str = "users") -> str:
    """Render consolidated owner-only admin workspace with 2 tabs (#users vs #ytlite)."""
    sec = "ytlite" if (section or "users").strip().lower() == "ytlite" else "users"
    u_cls = "" if sec == "users" else ' class="hidden" hidden'
    y_cls = "" if sec == "ytlite" else ' class="hidden" hidden'
    return (
        '<main class="container">'
        "<h1>系統管理</h1>"
        '<div id="admin-tabs" class="portal-tabs" role="tablist" aria-label="系統管理分頁">'
        f'<button type="button" id="admin-tab-users" class="portal-tab-btn" role="tab" data-admin-tab="users" aria-controls="users" aria-selected="{"true" if sec == "users" else "false"}">家庭成員</button>'
        f'<button type="button" id="admin-tab-ytlite" class="portal-tab-btn" role="tab" data-admin-tab="ytlite" aria-controls="config" aria-selected="{"true" if sec == "ytlite" else "false"}">媒體引擎設定</button>'
        "</div>"
        '<div id="admin-status" class="status-banner hidden"></div>'
        f'<div id="users"{u_cls}>'
        '<div id="users-status" class="status-banner hidden"></div>'
        '<section class="card"><div class="card-head">'
        '<div><h2>家庭成員與權限</h2>'
        '<p class="muted">產生邀請碼讓家人加入，設定每位成員是否可使用 YouTube 語音播放，或停用不再使用的帳號。</p></div>'
        '<div class="actions">'
        '<button type="button" id="users-refresh-btn" class="btn btn-sm">重新整理</button>'
        '<button type="button" id="users-create-invite-btn" class="btn btn-primary btn-sm">產生新邀請碼</button>'
        "</div></div>"
        '<div id="users-new-invite-box" class="callout hidden"></div>'
        '<div id="users-list" class="section-gap-sm"></div></section>'
        '<section class="card"><h2>歷史邀請碼紀錄</h2><div id="users-invites-list" class="section-gap-sm"></div></section>'
        "</div>"
        f'<div id="config"{y_cls}>'
        '<div id="ytlite-admin-warning" class="status-banner warn" role="alert">'
        "<strong>進階系統設定：</strong>此頁供機房部署與工程設定使用，一般家庭成員不需調整。健康指標、探測與佇列監控請至「系統資訊 → 媒體服務健康」。</div>"
        '<div id="ytlite-status" class="status-banner hidden"></div>'
        '<section class="card ytlite-health-card"><div class="card-head">'
        '<div><h2>媒體引擎參數與金鑰（ytlite）</h2>'
        '<p class="muted">系統層級 LAN 音訊服務開關、熱重載設定與 Service Bearer Token 安全管理（僅管理員可見）。</p></div>'
        '<div class="ytlite-quick-actions">'
        '<label class="toggle-pill"><input id="ytlite-enabled" type="checkbox"><span>啟用 ytlite 媒體</span></label>'
        '<button type="button" id="ytlite-save-btn" class="btn btn-primary">儲存並套用</button>'
        '<button type="button" id="ytlite-reset-btn" class="btn btn-warn">還原 TOML 預設</button>'
        "</div></div></section>"
        '<section class="card"><h3>連線、過濾與成員權限設定</h3><form id="ytlite-config-form"><div class="grid-2">'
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
        '<section class="card"><h3>Service Bearer Token 安全管理（hybrid / external_ytlite 備援用）</h3>'
        '<div id="yt-token-status-box" class="token-status-box"></div>'
        '<div class="toolbar section-gap-sm"><div class="field"><label for="yt-token-input">設定新 Portal 加密覆寫金鑰（AES-256-GCM 儲存，不回傳明文）</label>'
        '<input id="yt-token-input" type="password" autocomplete="off" placeholder="輸入 CT 105 ytlite Bearer Token"></div>'
        '<button type="button" id="yt-token-save-btn" class="btn btn-primary">加密儲存金鑰</button>'
        '<button type="button" id="yt-token-revert-btn" class="btn">切回本機檔案模式</button></div></section>'
        "</div></main>"
    )


__all__ = ["render_admin_body_html"]
