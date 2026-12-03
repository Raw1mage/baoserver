function setBanner(el, msg, isError = false) {
  return globalThis.BaoPortalCommon.setBanner(el, msg, isError);
}

async function apiJson(url, options = {}) {
  return globalThis.BaoPortalCommon.apiJson(url, options);
}

function confirmModal(title, message) {
  return globalThis.BaoPortalCommon.confirmModal(title, message);
}

function tokenizeShellCommand(cmd) {
  const normalized = String(cmd || "").replace(/\\\r?\n/g, " ");
  const tokens = [];
  let cur = "";
  let inToken = false;
  let quote = "";
  let i = 0;
  while (i < normalized.length) {
    const ch = normalized[i];
    if (quote === "'") {
      if (ch === "'") {
        quote = "";
      } else {
        cur += ch;
        inToken = true;
      }
      i += 1;
      continue;
    }
    if (quote === '"') {
      if (ch === '"') {
        quote = "";
      } else if (ch === "\\" && i + 1 < normalized.length) {
        const nxt = normalized[i + 1];
        if (nxt === "\n" || nxt === "\r") {
          // skip escaped newline
        } else if (nxt === '"' || nxt === "\\" || nxt === "$" || nxt === "`") {
          cur += nxt;
        } else {
          cur += ch + nxt;
        }
        inToken = true;
        i += 2;
        continue;
      } else {
        cur += ch;
        inToken = true;
      }
      i += 1;
      continue;
    }
    if (/\s/.test(ch)) {
      if (inToken) {
        tokens.push(cur);
        cur = "";
        inToken = false;
      }
      i += 1;
      continue;
    }
    if (ch === "$" && normalized[i + 1] === "'") {
      quote = "'";
      inToken = true;
      i += 2;
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      inToken = true;
      i += 1;
      continue;
    }
    if (ch === "\\" && i + 1 < normalized.length) {
      cur += normalized[i + 1];
      inToken = true;
      i += 2;
      continue;
    }
    cur += ch;
    inToken = true;
    i += 1;
  }
  if (quote) {
    throw new Error("curl 指令引號未閉合，請檢查後重試。");
  }
  if (inToken) {
    tokens.push(cur);
  }
  return tokens;
}

function parseCurlCommand(rawCmd) {
  const tokens = tokenizeShellCommand(rawCmd);
  if (tokens.length === 0) {
    throw new Error("請先貼上 curl 指令。");
  }
  let rawUrl = "";
  let apiKey = "";
  let keyHeaderKind = "";
  let model = "";
  const takeValueFlags = new Set([
    "-X", "--request", "-u", "--user", "--connect-timeout", "-m", "--max-time",
    "-A", "--user-agent", "-o", "--output", "-e", "--referer",
  ]);
  const headerFlags = new Set(["-H", "--header"]);
  const dataFlags = new Set(["-d", "--data", "--data-raw", "--data-binary", "--data-ascii"]);
  const urlFlags = new Set(["--url", "--location"]);

  function inspectHeader(hdrStr) {
    const idx = hdrStr.indexOf(":");
    if (idx <= 0) return;
    const hName = hdrStr.slice(0, idx).trim().toLowerCase();
    const hVal = hdrStr.slice(idx + 1).trim();
    if (!hVal) return;
    if (hName === "authorization") {
      const m = /^Bearer\s+(.+)$/i.exec(hVal);
      if (m && m[1].trim()) {
        apiKey = m[1].trim();
        keyHeaderKind = "bearer";
      }
    } else if (hName === "x-goog-api-key") {
      apiKey = hVal;
      keyHeaderKind = "x-goog-api-key";
    } else if ((hName === "api-key" || hName === "x-api-key") && !apiKey) {
      apiKey = hVal;
      keyHeaderKind = "api-key";
    }
  }

  function inspectData(bodyStr) {
    const trimmed = String(bodyStr || "").trim();
    if (!trimmed.startsWith("{")) return;
    try {
      const obj = JSON.parse(trimmed);
      if (obj && typeof obj.model === "string" && obj.model.trim()) {
        model = obj.model.trim();
      }
    } catch {
      // Ignore non-JSON payloads cleanly
    }
  }

  for (let i = 0; i < tokens.length; i += 1) {
    const tok = tokens[i];
    if (i === 0 && tok.toLowerCase() === "curl") continue;
    if (headerFlags.has(tok) && i + 1 < tokens.length) {
      inspectHeader(tokens[++i]);
      continue;
    }
    if (tok.startsWith("--header=")) {
      inspectHeader(tok.slice("--header=".length));
      continue;
    }
    if (dataFlags.has(tok) && i + 1 < tokens.length) {
      inspectData(tokens[++i]);
      continue;
    }
    if (
      tok.startsWith("--data=") ||
      tok.startsWith("--data-raw=") ||
      tok.startsWith("--data-binary=")
    ) {
      inspectData(tok.slice(tok.indexOf("=") + 1));
      continue;
    }
    if (urlFlags.has(tok) && i + 1 < tokens.length) {
      const cand = tokens[++i];
      if (/^https?:\/\//i.test(cand)) rawUrl = cand;
      continue;
    }
    if (tok.startsWith("--url=")) {
      const cand = tok.slice("--url=".length);
      if (/^https?:\/\//i.test(cand)) rawUrl = cand;
      continue;
    }
    if (takeValueFlags.has(tok) && i + 1 < tokens.length) {
      i += 1;
      continue;
    }
    if (!tok.startsWith("-") && /^https?:\/\//i.test(tok) && !rawUrl) {
      rawUrl = tok;
    }
  }

  if (!rawUrl && !apiKey && !model) {
    throw new Error("無法從指令中辨識 API URL、Authorization/API Key 或 model。");
  }

  let baseUrl = "";
  let host = "";
  let rawPath = "";
  if (rawUrl) {
    let parsed;
    try {
      parsed = new URL(rawUrl);
    } catch {
      throw new Error("解析到無效的 URL 格式。");
    }
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      throw new Error("僅支援 http:// 或 https:// 端點。");
    }
    host = parsed.hostname.toLowerCase();
    rawPath = parsed.pathname || "";
    const qKey = parsed.searchParams.get("key");
    if (qKey && !apiKey) {
      apiKey = qKey.trim();
    }
    parsed.searchParams.delete("key");

    let cleanPath = rawPath.replace(/\/+$/, "");
    const geminiMatch = /\/v1(?:beta)?\/models\/([^/:]+)(?::[A-Za-z]+)?$/i.exec(cleanPath);
    if (geminiMatch) {
      if (!model && geminiMatch[1]) {
        model = decodeURIComponent(geminiMatch[1]);
      }
      cleanPath = cleanPath.replace(/\/v1(?:beta)?\/models.*$/i, "");
    } else if (/\/chat\/completions$/i.test(cleanPath)) {
      cleanPath = cleanPath.replace(/\/chat\/completions$/i, "");
    } else if (/\/responses$/i.test(cleanPath)) {
      cleanPath = cleanPath.replace(/\/responses$/i, "");
    } else if (/\/models$/i.test(cleanPath)) {
      cleanPath = cleanPath.replace(/\/models$/i, "");
    }
    cleanPath = cleanPath.replace(/\/+$/, "");
    baseUrl = `${parsed.origin}${cleanPath}`;
  }

  let providerId = "openai_compat";
  if (
    host === "generativelanguage.googleapis.com" ||
    keyHeaderKind === "x-goog-api-key" ||
    /\/v1beta\/models/i.test(rawPath)
  ) {
    providerId = "gemini_ai_studio";
  } else if (host === "api.openai.com") {
    providerId = "openai";
  }

  return { providerId, baseUrl, apiKey, model };
}

function maskKeyNotice(key) {
  const s = String(key || "").trim();
  if (!s) return "未含金鑰";
  if (s.length >= 8) return `${s.slice(0, 4)}...${s.slice(-4)}`;
  return "****";
}

function initSettingsPage() {
  const form = document.getElementById("settings-form");
  const selectEl = document.getElementById("device-select");
  const statusEl = document.getElementById("settings-status");
  const byokForm = document.getElementById("byok-form");
  const byokStatus = document.getElementById("byok-status");
  const byokList = document.getElementById("byok-list");

  const voiceSelect = document.getElementById("tts_voice_select");
  const voiceCustom = document.getElementById("tts_voice_custom");
  const previewText = document.getElementById("tts_preview_text");
  const previewBtn = document.getElementById("tts-preview-btn");
  const previewStatus = document.getElementById("tts-preview-status");
  const previewAudio = document.getElementById("tts-preview-audio");

  const llmProviderEl = document.getElementById("llm_provider");
  const llmModelEl = document.getElementById("llm_model");
  const byokModelRow = document.getElementById("llm-model-byok-row");
  const byokModelHint = document.getElementById("llm-model-byok-hint");
  const applyByokModelBtn = document.getElementById("apply-byok-model-btn");

  const curlInput = document.getElementById("byok_curl_input");
  const curlParseBtn = document.getElementById("byok-curl-parse-btn");
  const byokTestBtn = document.getElementById("byok-test-btn");

  const routingAccountBadge = document.getElementById("routing-account-badge");
  const routingLlmBadge = document.getElementById("routing-llm-badge");
  const routingLlmSource = document.getElementById("routing-llm-source");
  const routingLlmModel = document.getElementById("routing-llm-model");
  const routingTtsBadge = document.getElementById("routing-tts-badge");
  const routingTtsSource = document.getElementById("routing-tts-source");
  const routingTtsVoice = document.getElementById("routing-tts-voice");

  let savedCredsByProvider = {};
  let lastPreviewObjectUrl = "";

  function isPresetVoice(val) {
    if (!voiceSelect || !val) return false;
    return Array.from(voiceSelect.options).some(
      (opt) => opt.value !== "__custom__" && opt.value === val
    );
  }

  function syncVoiceControls(voiceValue) {
    if (!voiceSelect || !voiceCustom) return;
    const clean = String(voiceValue || "Kore").trim() || "Kore";
    if (isPresetVoice(clean)) {
      voiceSelect.value = clean;
      voiceCustom.value = "";
      voiceCustom.className = "hidden section-gap-sm";
      voiceCustom.required = false;
    } else {
      voiceSelect.value = "__custom__";
      voiceCustom.value = clean;
      voiceCustom.className = "section-gap-sm";
      voiceCustom.required = true;
    }
  }

  function getSelectedVoice() {
    if (!voiceSelect) return "";
    if (voiceSelect.value === "__custom__") {
      return voiceCustom ? voiceCustom.value.trim() : "";
    }
    return voiceSelect.value;
  }

  if (voiceSelect && voiceCustom) {
    voiceSelect.addEventListener("change", () => {
      if (voiceSelect.value === "__custom__") {
        voiceCustom.className = "section-gap-sm";
        voiceCustom.required = true;
        voiceCustom.focus();
      } else {
        voiceCustom.className = "hidden section-gap-sm";
        voiceCustom.required = false;
      }
    });
  }

  function applyRoutingBadge(badgeEl, source) {
    if (!badgeEl) return;
    if (source === "host_cmsgw") {
      badgeEl.className = "badge badge-ok";
      badgeEl.textContent = "Host cmsgw";
    } else if (source === "byok" || source === "byok_gemini_ai_studio") {
      badgeEl.className = "badge badge-byok";
      badgeEl.textContent = "BYOK 自備金鑰";
    } else if (source === "blocked_byok_required") {
      badgeEl.className = "badge badge-warn";
      badgeEl.textContent = "未設定 BYOK（已阻斷）";
    } else {
      badgeEl.className = "badge badge-off";
      badgeEl.textContent = source || "未知";
    }
  }

  function renderRoutingSummary(routing) {
    const r = routing || {};
    const llm = r.llm || {};
    const tts = r.tts || {};
    if (routingAccountBadge) {
      if (llm.source === "blocked_byok_required" || tts.source === "blocked_byok_required") {
        routingAccountBadge.className = "badge badge-warn";
        routingAccountBadge.textContent = "需補齊 BYOK 金鑰";
      } else if (llm.source === "byok" || tts.source === "byok_gemini_ai_studio") {
        routingAccountBadge.className = "badge badge-byok";
        routingAccountBadge.textContent = "BYOK 路由啟用中";
      } else {
        routingAccountBadge.className = "badge badge-ok";
        routingAccountBadge.textContent = "Host cmsgw 就緒";
      }
    }
    applyRoutingBadge(routingLlmBadge, llm.source);
    if (routingLlmSource) {
      routingLlmSource.textContent = llm.account_label || "尚未讀取 LLM 路由資訊";
    }
    if (routingLlmModel) {
      routingLlmModel.textContent = llm.model
        ? `目前模型：${llm.model}（Provider: ${llm.provider_id || "-"}）`
        : `Provider: ${llm.provider_id || "-"}`;
    }
    applyRoutingBadge(routingTtsBadge, tts.source);
    if (routingTtsSource) {
      routingTtsSource.textContent = tts.account_label || "尚未讀取 TTS 路由資訊";
    }
    if (routingTtsVoice) {
      routingTtsVoice.textContent = `音色：${tts.voice || "Kore"} · 語速：${tts.speed ?? 1.0} · 模型：${tts.model || "-"}`;
    }
  }

  function updateByokModelHint() {
    if (!byokModelRow || !llmProviderEl || !byokModelHint) return;
    const lp = llmProviderEl.value;
    const cred = savedCredsByProvider[lp];
    if (cred && cred.default_model) {
      byokModelHint.textContent = `${lp} 已儲存預設模型：${cred.default_model}（模型欄留空時也會自動使用此模型）`;
      byokModelRow.className = "hint-row";
    } else {
      byokModelHint.textContent = "";
      byokModelRow.className = "hint-row hidden";
    }
  }

  if (llmProviderEl) {
    llmProviderEl.addEventListener("change", updateByokModelHint);
  }
  if (applyByokModelBtn && llmProviderEl && llmModelEl) {
    applyByokModelBtn.addEventListener("click", () => {
      const cred = savedCredsByProvider[llmProviderEl.value];
      if (cred && cred.default_model) {
        llmModelEl.value = cred.default_model;
      }
    });
  }

  async function runByokTest(payload) {
    setBanner(byokStatus, "正在測試 API 連線，請稍候…");
    try {
      const res = await apiJson("/api/portal/credentials/test", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      const detail = `${res.provider_id} · ${res.endpoint || "-"} · HTTP ${res.status_code} · ${res.latency_ms} ms${res.message ? ` — ${res.message}` : ""}`;
      setBanner(byokStatus, detail, !res.ok);
    } catch (err) {
      setBanner(byokStatus, err.message || "連線測試失敗", true);
    }
  }

  async function loadCredentials() {
    if (!byokList) return;
    try {
      const data = await apiJson("/api/portal/credentials");
      const creds = data.credentials || [];
      savedCredsByProvider = {};
      byokList.replaceChildren();
      if (creds.length === 0) {
        const p = document.createElement("p");
        p.className = "muted";
        p.textContent = "目前尚未設定任何自備 API 金鑰。";
        byokList.appendChild(p);
        updateByokModelHint();
        return;
      }
      for (const c of creds) {
        savedCredsByProvider[c.provider_id] = c;
        const row = document.createElement("div");
        row.className = "cred-item";
        const info = document.createElement("div");
        const title = document.createElement("strong");
        title.textContent = c.label
          ? `${c.label} · ${c.provider_id} (${c.key_masked})`
          : `${c.provider_id} (${c.key_masked})`;
        const metaParts = [];
        if (c.base_url) metaParts.push(`Endpoint: ${c.base_url}`);
        if (c.default_model) metaParts.push(`預設模型: ${c.default_model}`);
        metaParts.push(`更新於 ${c.updated_at}`);
        const meta = document.createElement("div");
        meta.className = "muted";
        meta.textContent = metaParts.join(" · ");
        info.appendChild(title);
        info.appendChild(meta);

        const rowActions = document.createElement("div");
        rowActions.className = "actions";

        const testBtn = document.createElement("button");
        testBtn.type = "button";
        testBtn.className = "btn btn-sm";
        testBtn.textContent = "測試";
        testBtn.addEventListener("click", () => runByokTest({ provider_id: c.provider_id }));

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "btn btn-danger btn-sm";
        delBtn.textContent = "刪除";
        delBtn.addEventListener("click", async () => {
          const ok = await confirmModal("刪除 API 金鑰", `確定要刪除 ${c.provider_id} 的 BYOK 金鑰嗎？`);
          if (!ok) return;
          try {
            await apiJson(`/api/portal/credentials/${encodeURIComponent(c.provider_id)}`, {
              method: "DELETE",
            });
            setBanner(byokStatus, `已刪除 ${c.provider_id} 金鑰。`);
            await loadCredentials();
            if (selectEl && selectEl.value) {
              await loadDeviceSettings(selectEl.value);
            }
          } catch (err) {
            setBanner(byokStatus, err.message || "刪除金鑰失敗", true);
          }
        });

        rowActions.appendChild(testBtn);
        rowActions.appendChild(delBtn);
        row.appendChild(info);
        row.appendChild(rowActions);
        byokList.appendChild(row);
      }
      updateByokModelHint();
    } catch (err) {
      setBanner(byokStatus, err.message || "載入 BYOK 金鑰失敗", true);
    }
  }

  if (curlParseBtn && curlInput) {
    curlParseBtn.addEventListener("click", () => {
      setBanner(byokStatus, "");
      try {
        const parsed = parseCurlCommand(curlInput.value);
        const provEl = document.getElementById("byok_provider");
        const urlEl = document.getElementById("byok_base_url");
        const keyEl = document.getElementById("byok_api_key");
        const modelEl = document.getElementById("byok_default_model");
        if (provEl) provEl.value = parsed.providerId;
        if (urlEl) urlEl.value = parsed.baseUrl || "";
        if (keyEl && parsed.apiKey) keyEl.value = parsed.apiKey;
        if (modelEl && parsed.model) modelEl.value = parsed.model;
        curlInput.value = "";
        const summaryParts = [
          `提供者: ${parsed.providerId}`,
          `URL: ${parsed.baseUrl || "(預設)"}`,
          `金鑰: ${maskKeyNotice(parsed.apiKey)}`,
        ];
        if (parsed.model) summaryParts.push(`預設模型: ${parsed.model}`);
        setBanner(byokStatus, `已在本機解析並清除原始指令（${summaryParts.join(" · ")}）。請確認後儲存或測試連線。`);
      } catch (err) {
        setBanner(byokStatus, err.message || "curl 指令解析失敗", true);
      }
    });
  }

  if (byokTestBtn) {
    byokTestBtn.addEventListener("click", () => {
      const providerId = document.getElementById("byok_provider").value;
      const baseUrl = document.getElementById("byok_base_url").value;
      const apiKey = document.getElementById("byok_api_key").value;
      const defaultModel = document.getElementById("byok_default_model").value;
      runByokTest({
        provider_id: providerId,
        base_url: baseUrl,
        api_key: apiKey,
        model: defaultModel,
      });
    });
  }

  if (byokForm) {
    byokForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      setBanner(byokStatus, "");
      const providerId = document.getElementById("byok_provider").value;
      const label = document.getElementById("byok_label").value;
      const baseUrl = document.getElementById("byok_base_url").value;
      const defaultModel = document.getElementById("byok_default_model").value;
      const keyInput = document.getElementById("byok_api_key");
      const apiKey = keyInput.value;
      try {
        const res = await apiJson(`/api/portal/credentials/${encodeURIComponent(providerId)}`, {
          method: "PUT",
          body: JSON.stringify({
            api_key: apiKey,
            base_url: baseUrl,
            label,
            default_model: defaultModel,
          }),
        });
        keyInput.value = "";
        const masked = (res.credential && res.credential.key_masked) || "";
        setBanner(byokStatus, `已加密儲存 ${providerId} 金鑰（${masked}）。`);
        await loadCredentials();
        if (selectEl && selectEl.value) {
          await loadDeviceSettings(selectEl.value);
        }
      } catch (err) {
        setBanner(byokStatus, err.message || "儲存金鑰失敗", true);
      }
    });
    loadCredentials();
  }

  if (previewBtn && previewAudio) {
    previewBtn.addEventListener("click", async () => {
      const voice = getSelectedVoice();
      if (!voice) {
        if (previewStatus) previewStatus.textContent = "請先選擇或輸入 TTS 音色名稱。";
        return;
      }
      const speedVal = Number(document.getElementById("tts_speed").value || 1.0);
      const ttsProvEl = document.getElementById("tts_provider");
      const devid = selectEl ? selectEl.value : "";
      const txt = previewText ? previewText.value.trim() : "";
      previewBtn.disabled = true;
      if (previewStatus) previewStatus.textContent = `正在以 ${voice} 合成試聽音訊…`;
      try {
        const resp = await fetch("/api/portal/tts/preview", {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": getCsrfToken(),
          },
          body: JSON.stringify({
            devid,
            voice,
            speed: speedVal,
            tts_provider: ttsProvEl ? ttsProvEl.value : "auto",
            text: txt,
          }),
        });
        if (!resp.ok) {
          let errPayload = {};
          try {
            errPayload = await resp.json();
          } catch {
            errPayload = {};
          }
          const msg = (errPayload.error && errPayload.error.message) || `試聽失敗 (HTTP ${resp.status})`;
          throw new Error(msg);
        }
        const blob = await resp.blob();
        if (lastPreviewObjectUrl) {
          URL.revokeObjectURL(lastPreviewObjectUrl);
        }
        lastPreviewObjectUrl = URL.createObjectURL(blob);
        previewAudio.src = lastPreviewObjectUrl;
        previewAudio.className = "preview-audio";
        previewAudio.play().catch(() => {});
        if (previewStatus) previewStatus.textContent = `試聽就緒：${voice}（可點擊播放鍵重聽）`;
      } catch (err) {
        if (previewStatus) previewStatus.textContent = err.message || "音色試聽失敗";
      } finally {
        previewBtn.disabled = false;
      }
    });
  }

  if (!form || !selectEl) return;

  async function loadDeviceSettings(devid) {
    if (!devid) return;
    setBanner(statusEl, "");
    try {
      const data = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`);
      const s = data.settings || {};
      document.getElementById("nickname").value = s.nickname || "";
      const ttsProvEl = document.getElementById("tts_provider");
      if (ttsProvEl) ttsProvEl.value = s.tts_provider || "auto";
      syncVoiceControls(s.tts_voice || "Kore");
      document.getElementById("tts_speed").value = s.tts_speed ?? 1.0;
      if (llmProviderEl) llmProviderEl.value = s.llm_provider || "auto";
      if (llmModelEl) llmModelEl.value = s.llm_model || "";
      document.getElementById("default_county").value = s.default_county || "臺北市";
      document.getElementById("system_prompt").value = s.system_prompt || "";
      document.getElementById("save_history").checked = Boolean(s.save_history);
      if (data.routing) {
        renderRoutingSummary(data.routing);
      }
      updateByokModelHint();
    } catch (err) {
      setBanner(statusEl, err.message || "讀取設定失敗", true);
    }
  }

  selectEl.addEventListener("change", () => loadDeviceSettings(selectEl.value));
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const devid = selectEl.value;
    if (!devid) return;
    setBanner(statusEl, "");
    const ttsProvEl = document.getElementById("tts_provider");
    const chosenVoice = getSelectedVoice();
    if (!chosenVoice) {
      setBanner(statusEl, "請選擇或輸入有效的 TTS 音色名稱。", true);
      return;
    }
    const payload = {
      nickname: document.getElementById("nickname").value,
      tts_provider: ttsProvEl ? ttsProvEl.value : "auto",
      tts_voice: chosenVoice,
      tts_speed: Number(document.getElementById("tts_speed").value),
      llm_provider: llmProviderEl ? llmProviderEl.value : "auto",
      llm_model: llmModelEl ? llmModelEl.value : "",
      default_county: document.getElementById("default_county").value,
      system_prompt: document.getElementById("system_prompt").value,
      save_history: document.getElementById("save_history").checked,
    };
    try {
      const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      if (res.routing) {
        renderRoutingSummary(res.routing);
      }
      setBanner(statusEl, "設定已儲存並即時生效（無需重啟服務）。");
    } catch (err) {
      setBanner(statusEl, err.message || "儲存設定失敗", true);
    }
  });

  if (selectEl.value) {
    loadDeviceSettings(selectEl.value);
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  await import("/portal/static/portal_common.js?v=6");
  const common = globalThis.BaoPortalCommon;
  common.bindLogout();
  const page = document.body.getAttribute("data-page") || "";
  if (page === "login") common.initLoginPage();
  else if (page === "register") common.initRegisterPage();
  else if (page === "dashboard") common.initDashboardPage();
  else if (page === "settings") initSettingsPage();
  else if (page === "history") common.initHistoryPage();
  else if (page === "ytlite") {
    import("/portal/static/ytlite.js?v=6").then(() => {
      if (typeof globalThis.initYtlitePage === "function") {
        globalThis.initYtlitePage({ apiJson, setBanner, confirmModal });
      }
    });
  } else if (page === "users") {
    import("/portal/static/users.js?v=6").then(() => {
      if (typeof globalThis.initUsersPage === "function") {
        globalThis.initUsersPage({ apiJson, setBanner, confirmModal });
      }
    });
  } else if (page === "media") {
    import("/portal/static/media_prefs.js?v=6").then(() => {
      if (typeof globalThis.initMediaPage === "function") {
        globalThis.initMediaPage({ apiJson, setBanner, confirmModal });
      }
    });
  }
});
