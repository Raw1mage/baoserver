"""SSR HTML body builder for /portal/settings (Layer 3 Vault & Layer 4 Per-Box Controls)."""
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
        '<section id="routing-card" class="card">'
        '<div class="card-head">'
        "<h2>目前生效路由與帳號來源</h2>"
        '<span id="routing-account-badge" class="badge badge-off">載入中</span>'
        "</div>"
        f'<div class="field"><label for="device-select">選擇裝置</label>{select_html}</div>'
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
        '<div class="card">'
        '<form id="settings-form">'
        '<div class="field"><label for="nickname">裝置暱稱</label>'
        '<input id="nickname" type="text" maxlength="64" placeholder="例如：客廳小豹"></div>'
        '<div class="field"><label for="llm_slot_id">AI 金鑰槽位（選「Zero-AI 純本機模式」可零成本只用本機指令）</label>'
        '<select id="llm_slot_id"><option value="none">none · Zero-AI 純本機模式（停用雲端 LLM）</option></select></div>'
        '<div class="field"><label for="tts_provider">TTS 語音合成來源</label>'
        f'<select id="tts_provider">{tts_provider_opts}</select></div>'
        '<div class="field"><label for="tts_slot_id">TTS 憑證槽位（當來源為 slot 時生效）</label>'
        '<select id="tts_slot_id"><option value="none">無（使用 sherpa_local 離線語音）</option></select></div>'
        '<div class="field"><label for="tts_voice_select">TTS 語音音色（Gemini 2.5 Flash 30 種預設音色或自訂）</label>'
        f'<select id="tts_voice_select">{voice_opts}</select>'
        '<input id="tts_voice_custom" type="text" maxlength="64" class="hidden section-gap-sm" placeholder="輸入自訂音色 ID（僅限英數字、_ 與 -）">'
        '<div class="tts-preview-bar">'
        '<input id="tts_preview_text" type="text" maxlength="80" placeholder="你好，我是小豹，這是目前選擇的語音音色試聽。">'
        '<button type="button" id="tts-preview-btn" class="btn btn-sm">🔊 試聽音色</button>'
        "</div>"
        '<div id="tts-preview-status" class="muted"></div>'
        '<audio id="tts-preview-audio" controls class="hidden preview-audio"></audio>'
        "</div>"
        '<div class="field"><label for="tts_speed">語速倍率 (0.5 - 2.0)</label>'
        '<input id="tts_speed" type="number" step="0.05" min="0.5" max="2.0" required></div>'
        '<div class="field"><label for="llm_provider">LLM 提供者（舊版相容欄位）</label>'
        f'<select id="llm_provider">{provider_opts}</select></div>'
        '<div class="field"><label for="llm_model">LLM 模型（留空則套用所選槽位之預設模型）</label>'
        f'<input id="llm_model" type="text" list="vertex-models-list" placeholder="留空則使用槽位預設模型"><datalist id="vertex-models-list">{model_opts}</datalist>'
        '<div id="llm-model-byok-row" class="hint-row hidden">'
        '<span id="llm-model-byok-hint" class="muted"></span>'
        '<button type="button" id="apply-byok-model-btn" class="btn btn-sm">套用預設模型</button>'
        "</div></div>"
        '<div class="field"><label for="default_county">預設天氣縣市</label>'
        f'<select id="default_county">{county_opts}</select></div>'
        '<div class="field"><label for="system_prompt">自訂系統提示詞（留空則使用系統預設）</label>'
        '<textarea id="system_prompt" maxlength="4000"></textarea></div>'
        '<div class="field"><label for="max_history_turns">對話記憶輪數 (0 - 20)</label>'
        '<input id="max_history_turns" type="number" min="0" max="20" step="1" value="10"></div>'
        '<div class="field"><label for="locale">音箱回覆語言 (Locale)</label>'
        '<select id="locale"><option value="zh-TW">zh-TW · 繁體中文（台灣）</option><option value="zh-CN">zh-CN · 簡體中文</option><option value="en-US">en-US · English</option></select></div>'
        '<div class="checkbox-row"><input id="clock_24h" type="checkbox" checked><label for="clock_24h">報時使用 24 小時制（關閉則改為 12 小時制）</label></div>'
        '<div class="checkbox-row">'
        '<input id="save_history" type="checkbox">'
        '<label for="save_history">儲存語音對話紀錄（關閉後不寫入逐字稿與回覆內容）</label>'
        "</div>"
        '<fieldset class="field"><legend>免 AI 本機即時控制（Zero-AI 獨立開關）</legend>'
        '<div id="zero-ai-controls-grid" class="checkbox-grid">'
        '<label><input type="checkbox" data-zai-key="volume" checked> 音量控制</label>'
        '<label><input type="checkbox" data-zai-key="clock" checked> 時間/日期查詢</label>'
        '<label><input type="checkbox" data-zai-key="bluetooth" checked> 藍牙控制</label>'
        '<label><input type="checkbox" data-zai-key="playback" checked> 播放控制</label>'
        '<label><input type="checkbox" data-zai-key="sleep_timer" checked> 睡眠定時</label>'
        '<label><input type="checkbox" data-zai-key="alarms_timers" checked> 鬧鐘與倒數計時</label>'
        "</div></fieldset>"
        '<fieldset class="field"><legend>勿擾模式 (DND) 時段</legend>'
        '<div class="checkbox-row"><input id="dnd_enabled" type="checkbox"><label for="dnd_enabled">啟用勿擾模式</label></div>'
        '<div class="actions"><input id="dnd_start_hhmm" type="text" value="23:00" placeholder="23:00">'
        '<input id="dnd_end_hhmm" type="text" value="07:00" placeholder="07:00"></div>'
        "</fieldset>"
        '<div class="actions"><button type="submit" class="btn btn-primary">儲存設定</button></div>'
        "</form></div>"
        '<section id="box-mqtt-remote-card" class="card section-gap">'
        '<div class="card-head">'
        "<h2>即時遠端遙控與推播（MQTT TLSv1.2 :1883）</h2>"
        '<span id="mqtt-online-badge" class="badge badge-off">離線</span>'
        "</div>"
        '<div id="mqtt-status-meta" class="muted">等待載入裝置 MQTT 連線狀態…</div>'
        '<div id="mqtt-remote-status" class="status-banner hidden"></div>'
        '<div id="mqtt-remote-panel" class="section-gap-sm"></div>'
        "</section>"
        '<section id="box-alarms-timers-card" class="card section-gap">'
        '<h2>鬧鐘與倒數計時器（每台音箱獨立管理）</h2>'
        '<div id="box-controls-status" class="status-banner hidden"></div>'
        '<div id="box-alarms-panel"></div>'
        '<div id="box-timers-panel" class="section-gap-sm"></div>'
        "</section>"
        '<section id="byok-card" class="card section-gap">'
        "<h2>個人加密憑證庫（Multi-Slot Vault · AES-256-GCM）</h2>"
        '<p class="muted">金鑰、cmsgw Ed25519 私鑰 PEM 與 GCP SA JSON 皆採帳號隔離加密儲存，絕不回傳明文。支援建立多個命名槽位給不同音箱選用。</p>'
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
        "</section></main>"
    )
