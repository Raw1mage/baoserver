"""SSR HTML body builder for /portal/settings (Causal Tabbed Box Config + Separated Vault)."""
from __future__ import annotations

from typing import Any, Callable

from baoserver.agent.llm_direct import ALLOWED_VERTEX_LLM_MODELS
from baoserver.agent.tools.weather import CANONICAL_LOCATIONS
from baoserver.portal.crypto import ALLOWED_PROVIDER_KINDS
from baoserver.portal.settings import (
    ALLOWED_SETTINGS_PROVIDERS,
    ALLOWED_TTS_PROVIDERS,
    GEMINI_TTS_VOICES,
)

_LLM_PROVIDER_LABELS: dict[str, str] = {
    "auto": "auto · 自動（跟隨槽位設定）",
    "vertex": "vertex · Vertex AI Relay (cmsgw)",
    "gemini_ai_studio": "gemini_ai_studio · Gemini AI Studio（自備 BYOK）",
    "openai": "openai · OpenAI 官方端點（自備 BYOK）",
    "openai_compat": "openai_compat · OpenAI 相容端點（自備 Base URL / BYOK）",
}

_TTS_PROVIDER_LABELS: dict[str, str] = {
    "sherpa_local": "sherpa_local · 本地 Sherpa VITS（免費離線預設）",
    "slot": "slot · 使用憑證庫 TTS 槽位",
    "auto": "auto · 自動",
    "vertex_cmsgw": "vertex_cmsgw · Vertex AI TTS (cmsgw)",
    "gemini_ai_studio": "gemini_ai_studio · Gemini AI Studio TTS",
}

_BYOK_PROVIDER_LABELS: dict[str, str] = {
    "cmsgw_relay": "cmsgw_relay · CMSAI Gateway 中繼（Inline Ed25519 PEM / Bearer）",
    "gcp_vertex": "gcp_vertex · GCP Vertex AI（Service Account JSON）",
    "gemini_ai_studio": "gemini_ai_studio · Gemini AI Studio（LLM + TTS）",
    "openai": "openai · OpenAI 官方端點",
    "openai_compat": "openai_compat · OpenAI 相容自訂端點",
}


def render_settings_body_html(*, select_html: str, esc_fn: Callable[[Any], str]) -> str:
    county_opts = "".join(
        f'<option value="{esc_fn(c)}">{esc_fn(c)}</option>' for c in CANONICAL_LOCATIONS
    )
    model_opts = "".join(
        f'<option value="{esc_fn(m)}"></option>' for m in ALLOWED_VERTEX_LLM_MODELS
    )
    provider_opts = "".join(
        f'<option value="{esc_fn(p)}">{esc_fn(_LLM_PROVIDER_LABELS.get(p, p))}</option>'
        for p in ALLOWED_SETTINGS_PROVIDERS
    )
    tts_provider_opts = "".join(
        f'<option value="{esc_fn(p)}">{esc_fn(_TTS_PROVIDER_LABELS.get(p, p))}</option>'
        for p in ALLOWED_TTS_PROVIDERS
    )
    voice_opts = "".join(
        f'<option value="{esc_fn(vid)}">{esc_fn(vlabel)}</option>'
        for vid, vlabel in GEMINI_TTS_VOICES
    ) + '<option value="__custom__">自訂音色名稱…</option>'
    byok_opts = "".join(
        f'<option value="{esc_fn(p)}">{esc_fn(_BYOK_PROVIDER_LABELS.get(p, p))}</option>'
        for p in ALLOWED_PROVIDER_KINDS
    )
    return (
        '<main class="container">'
        "<h1>音箱系統設定</h1>"
        '<div id="settings-status" class="status-banner hidden"></div>'
        # Top-level view switcher: Per-Box Settings vs Account Credential Vault
        '<div id="portal-main-views" class="main-view-tabs" role="tablist" aria-label="設定檢視切換">'
        '<button type="button" class="main-tab-btn" id="main-tab-box" role="tab" '
        'aria-selected="true" aria-controls="view-box-settings" data-main-view="box">🔊 單台音箱設定</button>'
        '<button type="button" class="main-tab-btn" id="main-tab-vault" role="tab" '
        'aria-selected="false" aria-controls="view-vault" data-main-view="vault">🔐 個人加密憑證庫（Vault）</button>'
        "</div>"
        '<div id="view-box-settings" role="tabpanel" aria-labelledby="main-tab-box">'
        # Box context header card (device selector + nickname + live routing + MQTT summary)
        '<section id="routing-card" class="card">'
        '<div class="card-head">'
        "<h2>目前音箱狀態與生效路由</h2>"
        '<div class="actions">'
        '<span id="routing-account-badge" class="badge badge-off">載入中</span>'
        '<span id="mqtt-online-badge" class="badge badge-off">離線</span>'
        "</div></div>"
        '<div class="grid-2">'
        f'<div class="field"><label for="device-select">選擇音箱</label>{select_html}</div>'
        '<div class="field"><label for="nickname">音箱暱稱</label>'
        '<input id="nickname" form="settings-form" type="text" maxlength="64" placeholder="例如：客廳小豹"></div>'
        "</div>"
        '<div id="routing-summary" class="routing-grid">'
        '<div class="routing-box">'
        '<div class="routing-head"><strong>LLM 推論路由</strong><span id="routing-llm-badge" class="badge badge-off">-</span></div>'
        '<div id="routing-llm-source" class="muted">請選擇裝置以檢視生效路由</div>'
        '<div id="routing-llm-model" class="routing-detail"></div>'
        "</div>"
        '<div class="routing-box">'
        '<div class="routing-head"><strong>TTS 語音合成路由</strong><span id="routing-tts-badge" class="badge badge-off">-</span></div>'
        '<div id="routing-tts-source" class="muted">請選擇裝置以檢視生效路由</div>'
        '<div id="routing-tts-voice" class="routing-detail"></div>'
        "</div>"
        "</div>"
        "</section>"
        # Switchable Category Tabs by Causal Effectiveness
        '<section id="box-tabs-card" class="card">'
        '<div id="portal-settings-tabs" class="tabs-bar" role="tablist" aria-label="音箱設定分類分頁">'
        '<button type="button" class="tab-btn" id="tab-btn-zero-ai" role="tab" aria-selected="true" '
        'aria-controls="panel-zero-ai" data-box-tab="zero-ai">⚡ 免 AI 本地功能</button>'
        '<button type="button" class="tab-btn" id="tab-btn-llm" role="tab" aria-selected="false" '
        'aria-controls="panel-llm" data-box-tab="llm">🧠 AI 模型與對話</button>'
        '<button type="button" class="tab-btn" id="tab-btn-tts" role="tab" aria-selected="false" '
        'aria-controls="panel-tts" data-box-tab="tts">🗣 語音合成與語言</button>'
        '<button type="button" class="tab-btn" id="tab-btn-mqtt" role="tab" aria-selected="false" '
        'aria-controls="panel-mqtt" data-box-tab="mqtt">📡 即時遙控與勿擾</button>'
        "</div>"
        # Tab 1: Zero-AI Local Controls (Always Effective)
        '<div id="panel-zero-ai" class="tab-panel-card" role="tabpanel" aria-labelledby="tab-btn-zero-ai">'
        '<p class="muted">此分頁功能完全於本機規則執行，不需雲端 AI 金鑰即可永遠生效。</p>'
        '<fieldset class="field"><legend>免 AI 本機即時控制（Zero-AI 獨立開關）</legend>'
        '<div id="zero-ai-controls-grid" class="checkbox-grid">'
        '<label><input type="checkbox" form="settings-form" data-zai-key="volume" checked> 音量控制</label>'
        '<label><input type="checkbox" form="settings-form" data-zai-key="clock" checked> 時間/日期查詢</label>'
        '<label><input type="checkbox" form="settings-form" data-zai-key="bluetooth" checked> 藍牙控制</label>'
        '<label><input type="checkbox" form="settings-form" data-zai-key="playback" checked> 播放控制</label>'
        '<label><input type="checkbox" form="settings-form" data-zai-key="sleep_timer" checked> 睡眠定時</label>'
        '<label><input type="checkbox" form="settings-form" data-zai-key="alarms_timers" checked> 鬧鐘與倒數計時</label>'
        "</div></fieldset>"
        '<div id="clock-24h-wrap" class="sub-setting checkbox-row">'
        '<input id="clock_24h" form="settings-form" type="checkbox" checked>'
        '<label for="clock_24h">報時使用 24 小時制（關閉則改為 12 小時制：上午/下午）</label>'
        "</div>"
        '<div class="checkbox-row">'
        '<input id="save_history" form="settings-form" type="checkbox">'
        '<label for="save_history">儲存語音對話紀錄（包含本地免 AI 指令與 AI 對話；關閉後不寫入逐字稿）</label>'
        "</div>"
        '<section id="box-alarms-timers-card" class="section-gap">'
        '<h3>鬧鐘與倒數計時器（每台音箱獨立管理）</h3>'
        '<div id="box-controls-status" class="status-banner hidden"></div>'
        '<div id="box-alarms-panel"></div>'
        '<div id="box-timers-panel" class="section-gap-sm"></div>'
        "</section>"
        "</div>"
        # Tab 2: LLM & Conversation (Causal visibility gated by valid active LLM slot)
        '<div id="panel-llm" class="tab-panel-card hidden" role="tabpanel" aria-labelledby="tab-btn-llm">'
        '<div class="field">'
        '<label for="llm_slot_id">AI 金鑰槽位（決定是否啟用雲端對話 LLM）</label>'
        '<div class="actions">'
        '<select id="llm_slot_id" form="settings-form"><option value="none">none · Zero-AI 純本機模式（停用雲端 LLM）</option></select>'
        '<button type="button" class="btn btn-sm js-open-vault">前往管理憑證槽位 →</button>'
        "</div></div>"
        '<div id="llm-disabled-notice" class="causal-notice">'
        '<span>目前為 <strong>Zero-AI 純本機模式</strong>（尚未選擇有效的 AI 憑證槽位）。選擇並啟用有效槽位後，模型覆寫、系統提示詞、記憶輪數與預設天氣縣市才會生效並顯示。</span>'
        '<button type="button" class="btn btn-sm js-open-vault">前往建立槽位</button>'
        "</div>"
        '<div id="llm-dependent-fields" class="hidden">'
        '<div class="field"><label for="llm_model">LLM 模型覆寫（留空則套用所選槽位之預設模型）</label>'
        f'<input id="llm_model" form="settings-form" type="text" list="vertex-models-list" placeholder="留空則使用槽位預設模型"><datalist id="vertex-models-list">{model_opts}</datalist>'
        '<div id="llm-model-byok-row" class="hint-row hidden">'
        '<span id="llm-model-byok-hint" class="muted"></span>'
        '<button type="button" id="apply-byok-model-btn" class="btn btn-sm">套用預設模型</button>'
        "</div></div>"
        '<div class="field"><label for="system_prompt">自訂系統提示詞（留空則使用系統預設）</label>'
        '<textarea id="system_prompt" form="settings-form" maxlength="4000"></textarea></div>'
        '<div class="grid-2">'
        '<div class="field"><label for="max_history_turns">對話記憶輪數 (0 - 20)</label>'
        '<input id="max_history_turns" form="settings-form" type="number" min="0" max="20" step="1" value="10"></div>'
        '<div class="field"><label for="default_county">預設天氣查詢縣市（AI 未指定地點時套用）</label>'
        f'<select id="default_county" form="settings-form">{county_opts}</select></div>'
        "</div>"
        '<details class="legacy-details"><summary>進階：舊版提供者相容欄位</summary>'
        '<div class="field section-gap-sm"><label for="llm_provider">LLM 提供者（舊版相容欄位）</label>'
        f'<select id="llm_provider" form="settings-form">{provider_opts}</select></div>'
        "</details>"
        "</div>"
        "</div>"
        # Tab 3: TTS & Language (Causal visibility gated by tts_provider & tts_slot_id)
        '<div id="panel-tts" class="tab-panel-card hidden" role="tabpanel" aria-labelledby="tab-btn-tts">'
        '<div class="grid-2">'
        '<div class="field"><label for="locale">音箱回覆語系 (Locale)</label>'
        '<select id="locale" form="settings-form"><option value="zh-TW">zh-TW · 繁體中文（台灣）</option><option value="zh-CN">zh-CN · 簡體中文</option><option value="en-US">en-US · English</option></select></div>'
        '<div class="field"><label for="tts_speed">語速倍率 (0.5 - 2.0)</label>'
        '<input id="tts_speed" form="settings-form" type="number" step="0.05" min="0.5" max="2.0" value="1.0" required></div>'
        "</div>"
        '<div class="field"><label for="tts_provider">TTS 語音合成引擎模式</label>'
        f'<select id="tts_provider" form="settings-form">{tts_provider_opts}</select></div>'
        '<div id="tts-local-notice" class="causal-notice">'
        '<span>目前使用免費離線 <strong>Sherpa VITS</strong> 引擎（無需雲端 API 金鑰，僅套用語系與語速，雲端多音色選擇不適用）。</span>'
        "</div>"
        '<div id="tts-slot-group" class="field hidden"><label for="tts_slot_id">TTS 憑證槽位（僅列出支援語音合成之槽位）</label>'
        '<div class="actions">'
        '<select id="tts_slot_id" form="settings-form"><option value="none">無（使用 sherpa_local 離線語音）</option></select>'
        '<button type="button" class="btn btn-sm js-open-vault">前往管理憑證槽位 →</button>'
        "</div></div>"
        '<div id="tts-slot-required-notice" class="causal-notice hidden">'
        '<span>請先選擇有效的雲端 TTS 憑證槽位後，Gemini 30 種雲端音色選擇才會啟用並生效。</span>'
        '<button type="button" class="btn btn-sm js-open-vault">前往建立槽位</button>'
        "</div>"
        '<div id="tts-cloud-voice-group" class="field hidden">'
        '<label for="tts_voice_select">雲端語音音色（Gemini 2.5 Flash 30 種預設音色或自訂）</label>'
        f'<select id="tts_voice_select" form="settings-form">{voice_opts}</select>'
        '<input id="tts_voice_custom" form="settings-form" type="text" maxlength="64" class="hidden section-gap-sm" placeholder="輸入自訂音色 ID（僅限英數字、_ 與 -）">'
        "</div>"
        '<div class="field"><label for="tts_preview_text">語音合成試聽（套用上方目前選擇的 TTS 來源與語速）</label>'
        '<div class="tts-preview-bar">'
        '<input id="tts_preview_text" type="text" maxlength="80" placeholder="你好，我是小豹，這是目前選擇的語音音色試聽。">'
        '<button type="button" id="tts-preview-btn" class="btn btn-sm">🔊 試聽語音</button>'
        "</div>"
        '<div id="tts-preview-status" class="muted"></div>'
        '<audio id="tts-preview-audio" controls class="hidden preview-audio"></audio>'
        "</div>"
        "</div>"
        # Tab 4: MQTT Remote Control & DND (Causal gating when MQTT offline)
        '<div id="panel-mqtt" class="tab-panel-card hidden" role="tabpanel" aria-labelledby="tab-btn-mqtt">'
        '<section id="box-mqtt-remote-card">'
        '<div class="card-head">'
        "<h3>即時遠端遙控與推播（MQTT TLSv1.2 :1883）</h3>"
        '<button type="button" id="mqtt-refresh-btn" class="btn btn-sm">重新整理連線狀態</button>'
        "</div>"
        '<div id="mqtt-status-meta" class="muted">等待載入裝置 MQTT 連線狀態…</div>'
        '<div id="mqtt-remote-status" class="status-banner hidden"></div>'
        '<div id="mqtt-offline-notice" class="causal-notice">'
        '<span>音箱目前尚未連線至本機 MQTT TLSv1.2 (`:1883`) 服務，即時遙控與廣播需待音箱上線後方可使用。下方勿擾排程仍可先編輯儲存。</span>'
        "</div>"
        '<div id="mqtt-remote-panel" class="section-gap-sm hidden"></div>'
        "</section>"
        '<fieldset class="field section-gap"><legend>勿擾模式 (DND) 時段</legend>'
        '<div class="checkbox-row"><input id="dnd_enabled" form="settings-form" type="checkbox"><label for="dnd_enabled">啟用勿擾模式</label></div>'
        '<div class="actions"><input id="dnd_start_hhmm" form="settings-form" type="text" value="23:00" placeholder="23:00">'
        '<input id="dnd_end_hhmm" form="settings-form" type="text" value="07:00" placeholder="07:00"></div>'
        '<p id="dnd-sync-hint" class="muted section-gap-sm">音箱在線時儲存將立即推播勿擾設定；離線時將先保存於資料庫。</p>'
        "</fieldset>"
        "</div>"
        "</section>"
        # Unified save bar for settings-form
        '<form id="settings-form" class="settings-save-bar" novalidate>'
        '<span class="muted">變更將即時套用至目前選取的音箱（無需重啟服務）。</span>'
        '<button type="submit" class="btn btn-primary">💾 儲存此音箱設定</button>'
        "</form>"
        "</div>"
        # Separated User-Level Credential Vault Panel
        '<div id="view-vault" class="hidden" role="tabpanel" aria-labelledby="main-tab-vault">'
        '<section id="byok-card" class="card">'
        "<h2>個人加密憑證庫（Multi-Slot Vault · AES-256-GCM）</h2>"
        '<p class="muted">此區為帳號層級（跨音箱共用）之金鑰與私鑰保險庫，採 AES-256-GCM 帳號隔離加密儲存。建立槽位後可回到「單台音箱設定」綁定給指定音箱。</p>'
        '<div id="byok-status" class="status-banner hidden"></div>'
        '<div class="curl-box">'
        '<label for="byok_curl_input">貼上 curl 指令快速解析（100% 瀏覽器本機解析，不送出原始指令且解析後立即清除）</label>'
        '<textarea id="byok_curl_input" placeholder="貼上 curl https://api.openai.com/v1/chat/completions -H \'Authorization: Bearer sk-...\' -d \'{\"model\":\"gpt-4o-mini\"}\'"></textarea>'
        '<div class="actions"><button type="button" id="byok-curl-parse-btn" class="btn btn-sm">解析 curl 並填入</button></div>'
        "</div>"
        '<form id="byok-form">'
        '<div class="field"><label for="byok_provider">憑證類型 (provider_kind)</label>'
        f'<select id="byok_provider">{byok_opts}</select></div>'
        '<div class="field"><label for="byok_label">槽位名稱（必填且同帳號唯一，最多 64 字）</label>'
        '<input id="byok_label" type="text" maxlength="64" placeholder="例如：Work cmsgw、家庭 Gemini" required></div>'
        '<div class="field"><label for="byok_base_url">Base URL（cmsgw_relay 與 openai_compat 必填）</label>'
        '<input id="byok_base_url" type="url" placeholder="https://api.openai.com/v1"></div>'
        '<div class="field"><label for="byok_default_model">預設模型（選填，例如 gemini-3-flash-preview、gpt-4o-mini）</label>'
        '<input id="byok_default_model" type="text" maxlength="128" placeholder="選填：未覆寫裝置模型時自動使用"></div>'
        '<div class="field"><label for="byok_api_key">API 金鑰 / Bearer Token</label>'
        '<input id="byok_api_key" type="password" autocomplete="off" placeholder="輸入金鑰後將加密儲存"></div>'
        '<div class="actions">'
        '<button type="submit" class="btn btn-primary">新增憑證槽位</button>'
        '<button type="button" id="byok-test-btn" class="btn">測試連線</button>'
        "</div>"
        "</form>"
        '<div id="byok-list" class="section-gap"></div>'
        "</section>"
        "</div>"
        "</main>"
    )
