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
    "auto": "auto · 自動（跟隨目前選擇的 AI 連線）",
    "gemini_ai_studio": "gemini_ai_studio · Google Gemini",
    "openai": "openai · OpenAI",
    "openai_compat": "openai_compat · OpenAI 相容服務",
    "vertex": "vertex · Vertex AI Relay (cmsgw)",
}

_TTS_PROVIDER_LABELS: dict[str, str] = {
    "sherpa_local": "免費本機語音（推薦，免金鑰）",
    "slot": "雲端 AI 語音（使用已連接的金鑰）",
    "auto": "自動（優先使用本機語音）",
    "gemini_ai_studio": "進階：指定 Gemini AI Studio 語音",
    "vertex_cmsgw": "進階：指定 Vertex AI 中繼語音",
}

_CONSUMER_PROVIDER_ORDER: tuple[str, ...] = (
    "gemini_ai_studio",
    "openai",
    "openai_compat",
    "cmsgw_relay",
    "gcp_vertex",
)

_BYOK_PROVIDER_LABELS: dict[str, str] = {
    "gemini_ai_studio": "Google Gemini API 金鑰（推薦）",
    "openai": "OpenAI API 金鑰",
    "openai_compat": "進階：OpenAI 相容端點（自架／第三方）",
    "cmsgw_relay": "進階／企業：CMSAI Gateway 中繼 (cmsgw_relay)",
    "gcp_vertex": "進階／企業：GCP Vertex AI (Service Account JSON)",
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
    ordered_kinds = [p for p in _CONSUMER_PROVIDER_ORDER if p in ALLOWED_PROVIDER_KINDS]
    ordered_kinds.extend(p for p in ALLOWED_PROVIDER_KINDS if p not in ordered_kinds)
    byok_opts = "".join(
        f'<option value="{esc_fn(p)}">{esc_fn(_BYOK_PROVIDER_LABELS.get(p, p))}</option>'
        for p in ordered_kinds
    )
    return (
        '<main class="container">'
        "<h1>聲音與 AI</h1>"
        '<div id="settings-status" class="status-banner hidden"></div>'
        # Top-level view switcher: My Speaker Settings vs AI Service Connection
        '<div id="portal-main-views" class="main-view-tabs" role="tablist" aria-label="設定檢視切換">'
        '<button type="button" class="main-tab-btn" id="main-tab-box" role="tab" '
        'aria-selected="true" aria-controls="view-box-settings" data-main-view="box">🔊 我的音箱設定</button>'
        '<button type="button" class="main-tab-btn" id="main-tab-vault" role="tab" '
        'aria-selected="false" aria-controls="view-vault" data-main-view="vault">🔑 AI 服務連線</button>'
        "</div>"
        '<div id="view-box-settings" role="tabpanel" aria-labelledby="main-tab-box">'
        # Box context header card
        '<section id="routing-card" class="card">'
        '<div class="card-head">'
        "<h2>目前音箱狀態</h2>"
        '<div class="actions">'
        '<span id="routing-account-badge" class="badge badge-off">載入中</span>'
        '<span id="mqtt-online-badge" class="badge badge-off">尚未上線</span>'
        "</div></div>"
        '<div class="grid-2">'
        f'<div class="field"><label for="device-select">選擇音箱</label>{select_html}</div>'
        '<div class="field"><label for="nickname">音箱暱稱（例如：客廳小豹）</label>'
        '<input id="nickname" form="settings-form" type="text" maxlength="64" placeholder="例如：客廳小豹"></div>'
        "</div>"
        '<div id="routing-summary" class="routing-grid">'
        '<div class="routing-box">'
        '<div class="routing-head"><strong>AI 智慧對話</strong><span id="routing-llm-badge" class="badge badge-off">-</span></div>'
        '<div id="routing-llm-source" class="muted">請選擇音箱以檢視狀態</div>'
        '<div id="routing-llm-model" class="routing-detail"></div>'
        "</div>"
        '<div class="routing-box">'
        '<div class="routing-head"><strong>音箱說話聲音</strong><span id="routing-tts-badge" class="badge badge-off">-</span></div>'
        '<div id="routing-tts-source" class="muted">請選擇音箱以檢視狀態</div>'
        '<div id="routing-tts-voice" class="routing-detail"></div>'
        "</div>"
        "</div>"
        "</section>"
        # Top-pinned speaker remote control card directly under device context card
        '<section id="box-mqtt-remote-card" class="card card-compact">'
        '<div class="card-head">'
        "<h2>遠端遙控音箱</h2>"
        '<button type="button" id="mqtt-refresh-btn" class="btn btn-sm">重新檢查連線</button>'
        "</div>"
        '<div id="mqtt-remote-status" class="status-banner hidden"></div>'
        '<div id="mqtt-offline-notice" class="causal-notice">'
        '<span>音箱目前尚未連上遠端遙控通道，待音箱上線後即可在這裡遙控音量、播放或請它說話。下方的設定分頁仍可先編輯並儲存。</span>'
        "</div>"
        '<div id="mqtt-remote-panel" class="section-gap-sm hidden"></div>'
        '<details class="legacy-details section-gap-sm"><summary>進階連線狀態</summary>'
        '<div id="mqtt-status-meta" class="muted section-gap-sm">等待載入裝置連線狀態…</div>'
        "</details>"
        "</section>"
        # Switchable Category Tabs by Causal Effectiveness
        '<section id="box-tabs-card" class="card">'
        '<div id="portal-settings-tabs" class="tabs-bar" role="tablist" aria-label="音箱設定分類分頁">'
        '<button type="button" class="tab-btn" id="tab-btn-zero-ai" role="tab" aria-selected="true" '
        'aria-controls="panel-zero-ai" data-box-tab="zero-ai">⚡ 免 AI 日常控制</button>'
        '<button type="button" class="tab-btn" id="tab-btn-llm" role="tab" aria-selected="false" '
        'aria-controls="panel-llm" data-box-tab="llm">🤖 AI 智慧對話</button>'
        '<button type="button" class="tab-btn" id="tab-btn-tts" role="tab" aria-selected="false" '
        'aria-controls="panel-tts" data-box-tab="tts">🗣 音箱語言與聲音</button>'
        '<button type="button" class="tab-btn" id="tab-btn-mqtt" role="tab" aria-selected="false" '
        'aria-controls="panel-mqtt" data-box-tab="mqtt">⏰ 鬧鐘與勿擾</button>'
        "</div>"
        # Tab 1: Zero-AI Local Controls (Always Effective)
        '<div id="panel-zero-ai" class="tab-panel-card" role="tabpanel" aria-labelledby="tab-btn-zero-ai">'
        '<p class="muted">這些日常功能全部在音箱本機運作，不需要連接 AI 金鑰就永遠可以使用。</p>'
        '<fieldset class="field"><legend>免 AI 日常指令開關</legend>'
        '<div id="zero-ai-controls-grid" class="checkbox-grid">'
        '<label><input type="checkbox" form="settings-form" data-zai-key="volume" checked> 調整音量</label>'
        '<label><input type="checkbox" form="settings-form" data-zai-key="clock" checked> 問時間與日期</label>'
        '<label><input type="checkbox" form="settings-form" data-zai-key="bluetooth" checked> 藍牙連線開關</label>'
        '<label><input type="checkbox" form="settings-form" data-zai-key="playback" checked> 音樂播放與暫停</label>'
        '<label><input type="checkbox" form="settings-form" data-zai-key="sleep_timer" checked> 睡眠倒數關機</label>'
        '<label><input type="checkbox" form="settings-form" data-zai-key="alarms_timers" checked> 鬧鐘與計時器</label>'
        "</div></fieldset>"
        '<div id="clock-24h-wrap" class="sub-setting checkbox-row">'
        '<input id="clock_24h" form="settings-form" type="checkbox" checked>'
        '<label for="clock_24h">報時使用 24 小時制（關閉則改為「上午／下午」12 小時制）</label>'
        "</div>"
        '<div class="checkbox-row">'
        '<input id="save_history" form="settings-form" type="checkbox">'
        '<label for="save_history">記錄對話內容（關閉後不會儲存你對音箱說過的話）</label>'
        "</div>"
        "</div>"
        # Tab 2: LLM & Conversation (Causal visibility gated by valid active LLM slot)
        '<div id="panel-llm" class="tab-panel-card hidden" role="tabpanel" aria-labelledby="tab-btn-llm">'
        '<div class="field">'
        '<label for="llm_slot_id">選擇已連接的 AI 服務</label>'
        '<div class="actions">'
        '<select id="llm_slot_id" form="settings-form"><option value="none">關閉 AI 對話（僅使用免費本機功能）</option></select>'
        '<button type="button" class="btn btn-sm js-open-vault">前往連接 Gemini / OpenAI →</button>'
        "</div></div>"
        '<div id="llm-disabled-notice" class="causal-notice">'
        '<span>目前為<strong>免費本機模式</strong>（音量、報時、鬧鐘與本機語音皆正常運作）。若想讓音箱回答各種問題或聊天，請先到「AI 服務連線」新增一組 Gemini 或 OpenAI 金鑰並於上方選取。</span>'
        '<button type="button" class="btn btn-sm btn-primary js-open-vault">新增 AI 連線</button>'
        "</div>"
        '<div id="llm-dependent-fields" class="hidden">'
        '<div class="field"><label for="system_prompt">說話個性設定（自訂系統提示詞，選填）</label>'
        '<textarea id="system_prompt" form="settings-form" maxlength="4000" placeholder="例如：請用親切溫暖的口吻回答長輩的問題，簡短明瞭。"></textarea></div>'
        '<div class="field"><label for="default_county">預設查詢天氣的縣市（未指定地點時自動查詢）</label>'
        f'<select id="default_county" form="settings-form">{county_opts}</select></div>'
        '<details class="legacy-details section-gap-sm"><summary>進階：微調 AI 模型與記憶設定</summary>'
        '<div class="field section-gap-sm"><label for="llm_model">指定 AI 模型（留空則使用這組連線的預設模型）</label>'
        f'<input id="llm_model" form="settings-form" type="text" list="vertex-models-list" placeholder="留空則使用連線預設模型"><datalist id="vertex-models-list">{model_opts}</datalist>'
        '<div id="llm-model-byok-row" class="hint-row hidden">'
        '<span id="llm-model-byok-hint" class="muted"></span>'
        '<button type="button" id="apply-byok-model-btn" class="btn btn-sm">套用預設模型</button>'
        "</div></div>"
        '<div class="field"><label for="max_history_turns">記住前幾輪對話（0 到 20 輪）</label>'
        '<input id="max_history_turns" form="settings-form" type="number" min="0" max="20" step="1" value="10"></div>'
        '<div class="field"><label for="llm_provider">舊版提供者相容設定</label>'
        f'<select id="llm_provider" form="settings-form">{provider_opts}</select></div>'
        "</details>"
        "</div>"
        "</div>"
        # Tab 3: TTS & Language (Causal visibility gated by tts_provider & tts_slot_id)
        '<div id="panel-tts" class="tab-panel-card hidden" role="tabpanel" aria-labelledby="tab-btn-tts">'
        '<div class="grid-2">'
        '<div class="field"><label for="locale">音箱使用的語言</label>'
        '<select id="locale" form="settings-form"><option value="zh-TW">繁體中文（台灣）</option><option value="zh-CN">簡體中文</option><option value="en-US">English</option></select></div>'
        '<div class="field"><label for="tts_speed">說話速度（0.5 最慢 ～ 2.0 最快）</label>'
        '<input id="tts_speed" form="settings-form" type="number" step="0.05" min="0.5" max="2.0" value="1.0" required></div>'
        "</div>"
        '<div class="field"><label for="tts_provider">音箱聲音來源</label>'
        f'<select id="tts_provider" form="settings-form">{tts_provider_opts}</select></div>'
        '<div id="tts-local-notice" class="causal-notice">'
        '<span>目前使用<strong>免費本機語音</strong>（無需 API 金鑰，音色固定但反應迅速，可直接於下方調整語速並試聽）。</span>'
        "</div>"
        '<div id="tts-slot-group" class="field hidden"><label for="tts_slot_id">選擇用來發聲的雲端 AI 連線</label>'
        '<div class="actions">'
        '<select id="tts_slot_id" form="settings-form"><option value="none">不使用（改用免費本機語音）</option></select>'
        '<button type="button" class="btn btn-sm js-open-vault">前往管理 AI 連線 →</button>'
        "</div></div>"
        '<div id="tts-slot-required-notice" class="causal-notice hidden">'
        '<span>請先選擇一組支援語音的雲端 AI 連線後，即可挑選 30 種以上雲端自然人聲音色。</span>'
        '<button type="button" class="btn btn-sm btn-primary js-open-vault">新增 AI 連線</button>'
        "</div>"
        '<div id="tts-cloud-voice-group" class="field hidden">'
        '<label for="tts_voice_select">雲端語音音色（多種自然人聲或自訂名稱）</label>'
        f'<select id="tts_voice_select" form="settings-form">{voice_opts}</select>'
        '<input id="tts_voice_custom" form="settings-form" type="text" maxlength="64" class="hidden section-gap-sm" placeholder="輸入自訂音色 ID（僅限英數字、_ 與 -）">'
        "</div>"
        '<div class="field"><label for="tts_preview_text">試聽目前聲音效果</label>'
        '<div class="tts-preview-bar">'
        '<input id="tts_preview_text" type="text" maxlength="80" placeholder="你好，我是小豹，這是目前的說話聲音。">'
        '<button type="button" id="tts-preview-btn" class="btn btn-sm">🔊 試聽聲音</button>'
        "</div>"
        '<div id="tts-preview-status" class="muted"></div>'
        '<audio id="tts-preview-audio" controls class="hidden preview-audio"></audio>'
        "</div>"
        "</div>"
        # Tab 4: Alarms, Timers & DND
        '<div id="panel-mqtt" class="tab-panel-card hidden" role="tabpanel" aria-labelledby="tab-btn-mqtt">'
        '<section id="box-alarms-timers-card">'
        '<h3>鬧鐘與倒數計時器</h3>'
        '<div id="box-controls-status" class="status-banner hidden"></div>'
        '<div id="box-alarms-panel"></div>'
        '<div id="box-timers-panel" class="section-gap-sm"></div>'
        "</section>"
        '<fieldset class="field section-gap"><legend>勿擾時段（休息時間自動小聲或靜音通知）</legend>'
        '<div class="checkbox-row"><input id="dnd_enabled" form="settings-form" type="checkbox"><label for="dnd_enabled">開啟勿擾時段</label></div>'
        '<div class="actions"><input id="dnd_start_hhmm" form="settings-form" type="text" value="23:00" placeholder="23:00">'
        '<input id="dnd_end_hhmm" form="settings-form" type="text" value="07:00" placeholder="07:00"></div>'
        '<p id="dnd-sync-hint" class="muted section-gap-sm">音箱在線時儲存將立即同步；離線時會先記下來，等上線後套用。</p>'
        "</fieldset>"
        "</div>"
        "</section>"
        # Unified save bar for settings-form (hidden when clean; paired Save + Cancel when dirty)
        '<form id="settings-form" class="settings-save-bar" novalidate>'
        '<span id="settings-dirty-hint" class="muted hidden">有尚未儲存的設定變更（按下儲存後立即套用到這台音箱）。</span>'
        '<div id="box-settings-actions" class="actions hidden" hidden>'
        '<button type="submit" id="box-settings-save-btn" class="btn btn-primary">💾 儲存此音箱設定</button>'
        '<button type="button" id="box-settings-cancel-btn" class="btn">取消</button>'
        "</div>"
        "</form>"
        "</div>"
        # Separated User-Level AI Service Connections Panel (Consumer-first + Progressive Disclosure)
        '<div id="view-vault" class="hidden" role="tabpanel" aria-labelledby="main-tab-vault">'
        '<section id="byok-card" class="card">'
        "<h2>AI 服務連線（選配）</h2>"
        '<p class="muted">不用連接 AI 服務也可直接使用音箱的報時、鬧鐘、音量與免費本機語音。若想開啟自由 AI 對話或使用雲端音色，請貼上您的 Google Gemini 或 OpenAI 金鑰（以加密方式安全保存在您的帳號下）。</p>'
        '<div id="byok-status" class="status-banner hidden"></div>'
        '<form id="byok-form">'
        '<div class="field"><label for="byok_provider">選擇 AI 服務</label>'
        f'<select id="byok_provider">{byok_opts}</select></div>'
        '<div class="field"><label for="byok_label">這組連線的名稱（選填）</label>'
        '<input id="byok_label" type="text" maxlength="64" placeholder="例如：家裡的 Gemini"></div>'
        '<div class="field"><label for="byok_api_key">API 金鑰</label>'
        '<input id="byok_api_key" type="password" autocomplete="off" placeholder="貼上您的 API Key（將加密儲存）"></div>'
        '<details id="vault-advanced-details" class="legacy-details section-gap-sm">'
        '<summary>進階／開發者自架與企業連線選項</summary>'
        '<div class="curl-box section-gap-sm">'
        '<label for="byok_curl_input">貼上 curl 指令快速解析（只在本機瀏覽器解析並立刻清除）</label>'
        '<textarea id="byok_curl_input" placeholder="貼上 curl https://api.openai.com/v1/chat/completions -H \'Authorization: Bearer sk-...\' -d \'{\"model\":\"gpt-4o-mini\"}\'"></textarea>'
        '<div class="actions"><button type="button" id="byok-curl-parse-btn" class="btn btn-sm">解析 curl 並填入</button></div>'
        "</div>"
        '<div class="field"><label for="byok_base_url">自訂網址 Base URL（僅自架／企業中繼需要）</label>'
        '<input id="byok_base_url" type="url" placeholder="https://api.openai.com/v1"></div>'
        '<div class="field"><label for="byok_default_model">預設模型（選填，例如 gemini-3-flash-preview、gpt-4o-mini）</label>'
        '<input id="byok_default_model" type="text" maxlength="128" placeholder="選填：未覆寫裝置模型時自動使用"></div>'
        '<div id="vault-extra-anchor"></div>'
        "</details>"
        '<div class="actions section-gap-sm">'
        '<button type="submit" id="byok-save-btn" class="btn btn-primary">測試並儲存</button>'
        '<button type="button" id="byok-test-btn" class="btn">僅測試連線</button>'
        "</div>"
        "</form>"
        '<div id="byok-list" class="section-gap"></div>'
        "</section>"
        "</div>"
        "</main>"
    )
