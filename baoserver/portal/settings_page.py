"""Flattened 1-level SSR HTML body builder for /portal/settings (A62)."""
from __future__ import annotations

from typing import Any, Callable

from baoserver.agent.llm_direct import ALLOWED_VERTEX_LLM_MODELS
from baoserver.agent.tools.weather import CANONICAL_LOCATIONS
from baoserver.portal.agent_routes import render_agents_panel_html
from baoserver.portal.crypto import ALLOWED_PROVIDER_KINDS
from baoserver.portal.settings import ALLOWED_TTS_PROVIDERS, GEMINI_TTS_VOICES

_TTS_PROVIDER_LABELS: dict[str, str] = {
    "sherpa_local": "免費本機語音（推薦，免金鑰）",
    "slot": "雲端 AI 語音（使用已連接的金鑰）",
    "auto": "自動（優先使用本機語音）",
    "gemini_ai_studio": "進階：指定 Gemini AI Studio 語音",
    "vertex_cmsgw": "進階：指定 Vertex AI 中繼語音",
}

_ADVANCED_PROVIDER_ORDER: tuple[str, ...] = (
    "cmsgw_relay",
    "gcp_vertex",
)

_ADVANCED_PROVIDER_LABELS: dict[str, str] = {
    "cmsgw_relay": "CMSAI Gateway 中繼 (cmsgw_relay)",
    "gcp_vertex": "GCP Vertex AI (Service Account JSON)",
}


def render_settings_body_html(*, select_html: str, esc_fn: Callable[[Any], str], section: str = "box") -> str:
    """Render consolidated 3-tab settings view (音箱能力與語音 / AI 模型與金鑰 / AI 代理 (MCP))."""
    sec = (section or "box").strip().lower()
    sec = sec if sec in ("box", "ai", "agents") else "box"
    box_cls = "" if sec == "box" else ' class="hidden" hidden'
    ai_cls = "" if sec == "ai" else ' class="hidden" hidden'
    ag_cls = "" if sec == "agents" else ' class="hidden" hidden'
    county_opts = "".join(f'<option value="{esc_fn(c)}">{esc_fn(c)}</option>' for c in CANONICAL_LOCATIONS)
    model_opts = "".join(f'<option value="{esc_fn(m)}"></option>' for m in ALLOWED_VERTEX_LLM_MODELS)
    tts_provider_opts = "".join(
        f'<option value="{esc_fn(p)}">{esc_fn(_TTS_PROVIDER_LABELS.get(p, p))}</option>'
        for p in ALLOWED_TTS_PROVIDERS
    )
    voice_opts = "".join(
        f'<option value="{esc_fn(vid)}">{esc_fn(vlabel)}</option>' for vid, vlabel in GEMINI_TTS_VOICES
    ) + '<option value="__custom__">自訂音色名稱…</option>'
    ordered_adv = [p for p in _ADVANCED_PROVIDER_ORDER if p in ALLOWED_PROVIDER_KINDS]
    adv_opts = "".join(
        f'<option value="{esc_fn(p)}">{esc_fn(_ADVANCED_PROVIDER_LABELS.get(p, p))}</option>' for p in ordered_adv
    )
    return (
        '<main class="container">'
        "<h1>音箱與 AI 設定</h1>"
        '<div id="settings-tabs" class="portal-tabs" role="tablist" aria-label="設定分頁">'
        f'<button type="button" id="settings-tab-box" class="portal-tab-btn" role="tab" data-settings-tab="box" aria-controls="settings-section-box" aria-selected="{"true" if sec == "box" else "false"}">音箱能力與語音</button>'
        f'<button type="button" id="settings-tab-ai" class="portal-tab-btn" role="tab" data-settings-tab="ai" aria-controls="settings-section-ai" aria-selected="{"true" if sec == "ai" else "false"}">AI 模型與金鑰</button>'
        f'<button type="button" id="settings-tab-agents" class="portal-tab-btn" role="tab" data-settings-tab="agents" aria-controls="settings-section-agents" aria-selected="{"true" if sec == "agents" else "false"}">AI 代理 (MCP)</button>'
        "</div>"
        '<div id="settings-status" class="status-banner hidden"></div>'
        f'<div id="settings-section-box"{box_cls}>'
        '<section id="box-identity-card" class="card">'
        '<div class="card-head"><h2>音箱識別與裝置生命週期</h2>'
        '<span class="muted">系統設定頁（鬧鐘與排程請至「鬧鐘與排程」）</span></div>'
        '<div class="grid-2">'
        f'<div class="field"><label for="device-select">選擇音箱</label>{select_html}</div>'
        '<div class="field"><label for="nickname">音箱暱稱（例如：客廳小豹）</label>'
        '<input id="nickname" form="settings-form" type="text" maxlength="64" placeholder="例如：客廳小豹"></div>'
        "</div>"
        '<details id="box-lifecycle-details" class="legacy-details section-gap-sm">'
        "<summary>重新配對／移轉與解除綁定</summary>"
        '<div id="box-lifecycle-status" class="status-banner hidden section-gap-sm"></div>'
        '<div id="box-lifecycle-actions" class="section-gap-sm"></div>'
        "</details></section>"
        '<section id="panel-zero-ai" class="card">'
        "<h2>⚡ 免 AI 日常控制</h2>"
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
        '<label for="clock_24h">報時使用 24 小時制（關閉則改為「上午／下午」12 小時制）</label></div>'
        '<div class="checkbox-row">'
        '<input id="save_history" form="settings-form" type="checkbox">'
        '<label for="save_history">記錄對話內容（關閉後不會儲存你對音箱說過的話）</label></div>'
        "</section>"
        '<section id="panel-tts" class="card">'
        "<h2>音箱語言與聲音</h2>"
        '<div class="grid-2">'
        '<div class="field"><label for="locale">音箱使用的語言</label>'
        '<select id="locale" form="settings-form"><option value="zh-TW">繁體中文（台灣）</option><option value="zh-CN">簡體中文</option><option value="en-US">English</option></select></div>'
        '<div class="field"><label for="tts_speed">說話速度（0.5 最慢 ～ 2.0 最快）</label>'
        '<input id="tts_speed" form="settings-form" type="number" step="0.05" min="0.5" max="2.0" value="1.0" required></div>'
        "</div>"
        '<div class="field"><label for="tts_provider">音箱聲音來源</label>'
        f'<select id="tts_provider" form="settings-form">{tts_provider_opts}</select></div>'
        '<div id="tts-local-notice" class="causal-notice">'
        "<span>目前使用<strong>免費本機語音</strong>（無需 API 金鑰，音色固定但反應迅速，可直接調整語速並試聽）。</span></div>"
        '<div id="tts-slot-group" class="field hidden"><label for="tts_slot_id">選擇用來發聲的雲端 AI 連線</label>'
        '<select id="tts_slot_id" form="settings-form"><option value="none">不使用（改用免費本機語音）</option></select></div>'
        '<div id="tts-slot-required-notice" class="causal-notice hidden">'
        "<span>目前尚未設定支援語音的雲端 AI 連線；未設定前仍可使用免費本機語音，或於「AI 人設與金鑰連線」新增支援語音的連線後再挑選雲端音色。</span></div>"
        '<div id="tts-cloud-voice-group" class="field hidden">'
        '<label for="tts_voice_select">雲端語音音色（多種自然人聲或自訂名稱）</label>'
        f'<select id="tts_voice_select" form="settings-form">{voice_opts}</select>'
        '<input id="tts_voice_custom" form="settings-form" type="text" maxlength="64" class="hidden section-gap-sm" placeholder="輸入自訂音色 ID（僅限英數字、_ 與 -）">'
        "</div>"
        '<div class="field"><label for="tts_preview_text">試聽目前聲音效果</label><div class="tts-preview-bar">'
        '<input id="tts_preview_text" type="text" maxlength="80" placeholder="你好，我是小豹，這是目前的說話聲音。">'
        '<button type="button" id="tts-preview-btn" class="btn btn-sm">試聽聲音</button></div>'
        '<div id="tts-preview-status" class="muted"></div>'
        '<audio id="tts-preview-audio" controls class="hidden preview-audio"></audio></div>'
        "</section>"
        "</div>"
        f'<div id="settings-section-ai"{ai_cls}>'
        '<section id="mcp-onboarding-promo-card" class="card mcp-promo-card">'
        '<div class="card-head"><div><h2>使用 MCP 代理連線（推薦）</h2>'
        '<p class="muted">只要 3 步驟產生一次性授權，即可將小豹音箱直接交給您的 OpenCode／Claude Code／Cursor 助理控制，免手動填寫繁瑣 API 金鑰與 cURL。</p>'
        '</div><a class="btn btn-primary" href="/portal/settings?section=agents">前往 AI 代理 (MCP) 分頁 →</a></div>'
        "</section>"
        '<details id="legacy-manual-api-details" class="legacy-details">'
        '<summary>進階手動設定（傳統 API）</summary>'
        '<section id="panel-llm" class="card section-gap-sm">'
        "<h2>單台音箱 AI 說話人設（裝置層級）</h2>"
        '<p id="llm-target-device-hint" class="muted">以下設定僅套用至目前選取的這台音箱。</p>'
        '<div class="field"><label for="llm_slot_id">選擇已連接的 AI 服務</label>'
        '<div class="actions"><select id="llm_slot_id" form="settings-form"><option value="none">關閉 AI 對話（僅使用免費本機功能）</option></select>'
        '<a class="btn btn-sm" href="#byok-card">管理帳號金鑰連線 →</a></div></div>'
        '<div id="llm-disabled-notice" class="causal-notice">'
        "<span>目前為<strong>免費本機模式</strong>（音量、報時、鬧鐘與本機語音皆正常運作）。若想讓音箱回答各種問題或聊天，請於「帳號金鑰保管庫」新增一組 Gemini 或 OpenAI 金鑰並選取。</span>"
        '<a class="btn btn-sm btn-primary" href="#byok-card">新增帳號 AI 連線</a></div>'
        '<div id="llm-dependent-fields" class="hidden">'
        '<div class="field"><label for="system_prompt">說話個性設定（自訂系統提示詞，選填）</label>'
        '<textarea id="system_prompt" form="settings-form" maxlength="4000" placeholder="例如：請用親切溫暖的口吻回答長輩的問題，簡短明瞭。"></textarea></div>'
        '<div class="field"><label for="default_county">預設查詢天氣的縣市（未指定地點時自動查詢）</label>'
        f'<select id="default_county" form="settings-form">{county_opts}</select></div>'
        '<details class="legacy-details section-gap-sm"><summary>進階：微調 AI 模型與記憶設定</summary>'
        '<div class="field section-gap-sm"><label for="llm_model">指定 AI 模型（留空則使用這組連線的預設模型）</label>'
        f'<input id="llm_model" form="settings-form" type="text" list="vertex-models-list" placeholder="留空則使用連線預設模型"><datalist id="vertex-models-list">{model_opts}</datalist>'
        '<div id="llm-model-byok-row" class="hint-row hidden"><span id="llm-model-byok-hint" class="muted"></span>'
        '<button type="button" id="apply-byok-model-btn" class="btn btn-sm">套用預設模型</button></div></div>'
        '<div class="field"><label for="max_history_turns">記住前幾輪對話（0 到 20 輪）</label>'
        '<input id="max_history_turns" form="settings-form" type="number" min="0" max="20" step="1" value="10"></div>'
        "</details></div></section>"
        '<section id="byok-card" class="card section-gap-sm">'
        "<h2>帳號金鑰保管庫（BYOK · 全帳號共用）</h2>"
        '<p class="muted">此區金鑰屬於<strong>您的個人帳號</strong>（所有音箱皆可選用）。不用連接 AI 服務也可直接使用免費本機語音與日常控制。</p>'
        '<div id="byok-status" class="status-banner hidden"></div>'
        '<div id="vault-tabs" class="portal-tabs" role="tablist" aria-label="選擇 AI 服務">'
        '<button type="button" id="vault-tab-vertex_oauth" class="portal-tab-btn" role="tab" data-vault-tab="vertex_oauth" value="vertex_oauth" aria-controls="vault-panel-vertex_oauth" aria-selected="true">Vertex AI (Google 授權)</button>'
        '<button type="button" id="vault-tab-gemini_ai_studio" class="portal-tab-btn" role="tab" data-vault-tab="gemini_ai_studio" value="gemini_ai_studio" aria-controls="vault-panel-gemini_ai_studio" aria-selected="false">Gemini API Key</button>'
        '<button type="button" id="vault-tab-openai" class="portal-tab-btn" role="tab" data-vault-tab="openai" value="openai" aria-controls="vault-panel-openai" aria-selected="false">OpenAI / 相容</button>'
        '<button type="button" id="vault-tab-advanced" class="portal-tab-btn" role="tab" data-vault-tab="advanced" value="advanced" aria-controls="vault-panel-advanced" aria-selected="false">進階／自架中繼</button>'
        "</div>"
        '<div id="vault-tab-panels" class="vault-tab-panels">'
        '<div id="vault-panel-vertex_oauth" class="vault-tab-panel" role="tabpanel" aria-labelledby="vault-tab-vertex_oauth">'
        '<form id="vault-form-vertex-oauth" class="vault-pipeline-form">'
        '<p id="vault-oauth-hint" class="muted vault-tab-hint">透過 Google 帳號安全授權存取 Vertex AI，無須匯出私鑰 JSON。</p>'
        '<div class="vault-fields-stack">'
        '<div class="field"><label for="vault_vertex_project">GCP Project ID</label>'
        '<input id="vault_vertex_project" type="text" maxlength="128" placeholder="例如：my-gcp-project-id" required></div>'
        '<div class="field"><label for="vault_vertex_label">連線名稱（選填）</label>'
        '<input id="vault_vertex_label" type="text" maxlength="64" placeholder="例如：家裡的 Vertex AI"></div>'
        "</div>"
        '<div class="actions vault-panel-actions">'
        '<button type="submit" id="vault-oauth-connect-btn" class="btn btn-primary">連結 Google 帳號</button>'
        "</div></form></div>"
        '<div id="vault-panel-gemini_ai_studio" class="vault-tab-panel hidden" role="tabpanel" aria-labelledby="vault-tab-gemini_ai_studio" hidden>'
        '<form id="vault-form-gemini" class="vault-pipeline-form">'
        '<p class="muted vault-tab-hint">貼上 Google AI Studio 的 Gemini API 金鑰，即可啟用對話與雲端語音。</p>'
        '<div class="vault-fields-stack">'
        '<div class="field"><label for="vault_gemini_key">API 金鑰</label>'
        '<input id="vault_gemini_key" type="password" autocomplete="off" placeholder="貼上 AIza... API Key（將加密儲存）" required></div>'
        '<div class="field"><label for="vault_gemini_label">連線名稱（選填）</label>'
        '<input id="vault_gemini_label" type="text" maxlength="64" placeholder="例如：家裡的 Gemini"></div>'
        "</div>"
        '<div class="actions vault-panel-actions">'
        '<button type="submit" id="vault-gemini-save-btn" class="btn btn-primary">測試並儲存</button>'
        '<button type="button" id="vault-gemini-test-btn" class="btn">僅測試連線</button>'
        "</div></form></div>"
        '<div id="vault-panel-openai" class="vault-tab-panel hidden" role="tabpanel" aria-labelledby="vault-tab-openai" hidden>'
        '<form id="vault-form-openai" class="vault-pipeline-form">'
        '<p class="muted vault-tab-hint">使用 OpenAI 官方金鑰，或選填自訂 Base URL 連接相容端點。</p>'
        '<div class="vault-fields-openai">'
        '<div class="field"><label for="vault_openai_key">API 金鑰</label>'
        '<input id="vault_openai_key" type="password" autocomplete="off" placeholder="貼上 sk-... API Key（將加密儲存）" required></div>'
        '<div class="field"><label for="vault_openai_label">連線名稱（選填）</label>'
        '<input id="vault_openai_label" type="text" maxlength="64" placeholder="例如：我的 OpenAI"></div>'
        '<div class="field vault-field-span-2"><label for="vault_openai_base_url">自訂網址 Base URL（選填）</label>'
        '<input id="vault_openai_base_url" type="url" placeholder="留空使用 OpenAI 官方；相容端點請填 https://.../v1"></div>'
        "</div>"
        '<div class="actions vault-panel-actions">'
        '<button type="submit" id="vault-openai-save-btn" class="btn btn-primary">測試並儲存</button>'
        '<button type="button" id="vault-openai-test-btn" class="btn">僅測試連線</button>'
        "</div></form></div>"
        '<div id="vault-panel-advanced" class="vault-tab-panel hidden" role="tabpanel" aria-labelledby="vault-tab-advanced" hidden>'
        '<p class="muted vault-tab-hint">供開發者與企業維運：貼上 cURL 快速匯入，或設定 cmsgw_relay / GCP Service Account。</p>'
        '<details id="vault-advanced-details" class="legacy-details section-gap-sm">'
        "<summary>進階／開發者自架與企業連線選項</summary>"
        '<div class="curl-box section-gap-sm"><label for="byok_curl_input">貼上 curl 指令快速解析（只在本機瀏覽器解析並立刻清除）</label>'
        '<textarea id="byok_curl_input" placeholder="貼上 curl https://api.openai.com/v1/chat/completions -H \'Authorization: Bearer sk-...\' -d \'{\"model\":\"gpt-4o-mini\"}\'"></textarea>'
        '<div class="actions"><button type="button" id="byok-curl-parse-btn" class="btn btn-sm">解析 curl 並填入</button></div></div>'
        '<form id="byok-form" class="section-gap-sm">'
        '<div class="field"><label for="byok_provider">選擇進階服務</label>'
        f'<select id="byok_provider">{adv_opts}</select></div>'
        '<div class="grid-2">'
        '<div class="field"><label for="byok_label">這組連線的名稱（選填）</label>'
        '<input id="byok_label" type="text" maxlength="64" placeholder="例如：Host cmsgw Slot"></div>'
        '<div class="field"><label for="byok_default_model">預設模型（選填）</label>'
        '<input id="byok_default_model" type="text" maxlength="128" placeholder="選填：例如 gemini-3-flash-preview"></div>'
        "</div>"
        '<div id="vault-adv-relay-fields">'
        '<div class="field"><label for="byok_base_url">自訂網址 Base URL（cmsgw_relay 必填）</label>'
        '<input id="byok_base_url" type="url" placeholder="http://192.168.50.10:1080"></div>'
        '<div class="grid-2">'
        '<div class="field"><label for="byok_client_id">cmsgw Client ID</label>'
        '<input id="byok_client_id" type="text" placeholder="baoserver"></div>'
        '<div class="field"><label for="byok_account_mode">cmsgw 帳號模式</label>'
        '<select id="byok_account_mode"><option value="pinned">pinned · 指定固定帳號</option>'
        '<option value="gemini_cli_pool">gemini_cli_pool · 共用帳號池 (Opt-in)</option></select></div>'
        "</div>"
        '<div id="byok-pinned-wrap" class="field"><label for="byok_pinned_account_id">Pinned Account ID（pinned 模式必填）</label>'
        '<input id="byok_pinned_account_id" type="text" placeholder="gemini-cli-subscription-..."></div>'
        '<div class="field"><label for="byok_auth_mode">cmsgw 認證方式</label>'
        '<select id="byok_auth_mode"><option value="ed25519">Ed25519 私鑰 PEM（AES-GCM 內嵌加密儲存）</option>'
        '<option value="bearer">Bearer Token</option></select></div>'
        '<div id="byok-pem-wrap" class="field"><label for="byok_ed25519_pem">Ed25519 私鑰 PEM 內容</label>'
        '<textarea id="byok_ed25519_pem" rows="4" placeholder="-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----"></textarea></div>'
        '<div id="byok-bearer-wrap" class="field hidden" hidden><label for="byok_bearer_token">Bearer Token</label>'
        '<input id="byok_bearer_token" type="password" autocomplete="off" placeholder="貼上 Bearer Token"></div>'
        "</div>"
        '<div id="vault-adv-gcp-sa-fields" class="hidden" hidden>'
        '<div class="field"><label for="byok_sa_json">GCP Service Account JSON</label>'
        '<textarea id="byok_sa_json" rows="4" placeholder=\'{"type":"service_account","project_id":...}\'></textarea></div>'
        "</div>"
        '<div class="grid-2">'
        '<div class="field"><label for="byok_gcp_project">GCP Project ID</label>'
        '<input id="byok_gcp_project" type="text" placeholder="my-gcp-project-id"></div>'
        '<div class="field"><label for="byok_gcp_location">GCP Location</label>'
        '<input id="byok_gcp_location" type="text" value="us-central1" placeholder="us-central1"></div>'
        "</div>"
        '<div class="actions section-gap-sm">'
        '<button type="submit" id="byok-save-btn" class="btn btn-primary">測試並儲存</button>'
        '<button type="button" id="byok-test-btn" class="btn">僅測試連線</button>'
        "</div></form></details></div>"
        '</div><div id="byok-list" class="section-gap"></div></section></details></div>'
        f'<div id="settings-section-agents"{ag_cls}>{render_agents_panel_html()}</div>'
        '<form id="settings-form" class="settings-save-bar" novalidate>'
        '<span id="settings-dirty-hint" class="muted hidden">有尚未儲存的設定變更（按下儲存後立即套用到這台音箱）。</span>'
        '<div id="box-settings-actions" class="actions hidden" hidden>'
        '<button type="submit" id="box-settings-save-btn" class="btn btn-primary">儲存此音箱設定</button>'
        '<button type="button" id="box-settings-cancel-btn" class="btn">取消</button>'
        "</div></form></main>"
    )
