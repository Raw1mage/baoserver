function setBanner(el, msg, isError = false) {
  return globalThis.BaoPortalCommon.setBanner(el, msg, isError);
}

async function apiJson(url, options = {}) {
  return globalThis.BaoPortalCommon.apiJson(url, options);
}

function confirmModal(title, message) {
  return globalThis.BaoPortalCommon.confirmModal(title, message);
}

function withButtonBusy(btn, busyText, fn) {
  return globalThis.BaoPortalCommon.withButtonBusy(btn, busyText, fn);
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
  let loadedSlots = [];
  let lastPreviewObjectUrl = "";

  function setVisible(node, visible) {
    if (!node) return;
    node.hidden = !visible;
    if (visible) node.classList.remove("hidden");
    else node.classList.add("hidden");
  }

  function activateTabGroup(tabButtons, targetKey, attrName) {
    tabButtons.forEach((btn) => {
      const active = btn.getAttribute(attrName) === targetKey;
      btn.setAttribute("aria-selected", active ? "true" : "false");
      const panelId = btn.getAttribute("aria-controls");
      const panel = panelId ? document.getElementById(panelId) : null;
      setVisible(panel, active);
    });
  }

  const mainTabBtns = Array.from(document.querySelectorAll("[data-main-view]"));
  const boxTabBtns = Array.from(document.querySelectorAll("[data-box-tab]"));
  if (mainTabBtns.length) {
    mainTabBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        activateTabGroup(mainTabBtns, btn.getAttribute("data-main-view"), "data-main-view");
      });
    });
  }
  if (boxTabBtns.length) {
    boxTabBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        activateTabGroup(boxTabBtns, btn.getAttribute("data-box-tab"), "data-box-tab");
      });
    });
  }
  document.querySelectorAll(".js-open-vault").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (mainTabBtns.length) {
        activateTabGroup(mainTabBtns, "vault", "data-main-view");
      }
      const vaultCard = document.getElementById("byok-card");
      if (vaultCard && typeof vaultCard.scrollIntoView === "function") {
        vaultCard.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });
  });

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
    if (source === "zero_ai") {
      badgeEl.className = "badge badge-off";
      badgeEl.textContent = "Zero-AI 純本機";
    } else if (source === "sherpa_local") {
      badgeEl.className = "badge badge-ok";
      badgeEl.textContent = "Sherpa 離線 TTS";
    } else if (source === "host_cmsgw") {
      badgeEl.className = "badge badge-ok";
      badgeEl.textContent = "Host cmsgw";
    } else if (source === "byok" || source === "byok_gemini_ai_studio" || source === "slot") {
      badgeEl.className = "badge badge-byok";
      badgeEl.textContent = "Vault 自備槽位";
    } else if (source === "blocked_byok_required") {
      badgeEl.className = "badge badge-warn";
      badgeEl.textContent = "未設定金鑰（已阻斷）";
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
        routingAccountBadge.textContent = "需設定憑證槽位";
      } else if (llm.source === "zero_ai") {
        routingAccountBadge.className = "badge badge-off";
        routingAccountBadge.textContent = "Zero-AI 純本機模式";
      } else if (llm.source === "byok" || tts.source === "byok_gemini_ai_studio" || tts.source === "slot") {
        routingAccountBadge.className = "badge badge-byok";
        routingAccountBadge.textContent = "Vault 槽位路由啟用中";
      } else {
        routingAccountBadge.className = "badge badge-ok";
        routingAccountBadge.textContent = "本地語音 / 預設就緒";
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

  const llmSlotEl = document.getElementById("llm_slot_id");
  const ttsProvEl = document.getElementById("tts_provider");
  const ttsSlotEl = document.getElementById("tts_slot_id");
  const clockCheckbox = document.querySelector('[data-zai-key="clock"]');
  const clock24hWrap = document.getElementById("clock-24h-wrap");
  const llmDisabledNotice = document.getElementById("llm-disabled-notice");
  const llmDependentFields = document.getElementById("llm-dependent-fields");
  const ttsLocalNotice = document.getElementById("tts-local-notice");
  const ttsSlotGroup = document.getElementById("tts-slot-group");
  const ttsSlotRequiredNotice = document.getElementById("tts-slot-required-notice");
  const ttsCloudVoiceGroup = document.getElementById("tts-cloud-voice-group");

  function findSlotById(slotId) {
    if (!slotId || slotId === "none") return null;
    return loadedSlots.find((s) => s.slot_id === slotId) || null;
  }

  function syncZeroAiCausalVisibility() {
    if (clock24hWrap && clockCheckbox) {
      setVisible(clock24hWrap, Boolean(clockCheckbox.checked));
    }
  }

  function syncLlmCausalVisibility() {
    const slotId = llmSlotEl ? llmSlotEl.value : "none";
    const slot = findSlotById(slotId);
    const active = Boolean(slot);
    setVisible(llmDependentFields, active);
    setVisible(llmDisabledNotice, !active);
    if (active && llmProviderEl) {
      const kindToLegacy = {
        cmsgw_relay: "vertex",
        gcp_vertex: "vertex",
        gemini_ai_studio: "gemini_ai_studio",
        openai: "openai",
        openai_compat: "openai_compat",
      };
      if (kindToLegacy[slot.provider_kind]) {
        llmProviderEl.value = kindToLegacy[slot.provider_kind];
      }
    }
    updateByokModelHint();
  }

  function syncTtsCausalVisibility() {
    const prov = ttsProvEl ? ttsProvEl.value : "sherpa_local";
    const isLocal = prov === "sherpa_local" || prov === "auto";
    if (isLocal) {
      setVisible(ttsLocalNotice, true);
      setVisible(ttsSlotGroup, false);
      setVisible(ttsSlotRequiredNotice, false);
      setVisible(ttsCloudVoiceGroup, false);
      return;
    }
    setVisible(ttsLocalNotice, false);
    setVisible(ttsSlotGroup, true);
    const ttsSlotId = ttsSlotEl ? ttsSlotEl.value : "none";
    const slotValid = Boolean(findSlotById(ttsSlotId));
    setVisible(ttsCloudVoiceGroup, slotValid);
    setVisible(ttsSlotRequiredNotice, !slotValid);
  }

  function syncAllCausalVisibility() {
    syncZeroAiCausalVisibility();
    syncLlmCausalVisibility();
    syncTtsCausalVisibility();
  }

  if (clockCheckbox) clockCheckbox.addEventListener("change", syncZeroAiCausalVisibility);
  if (llmSlotEl) llmSlotEl.addEventListener("change", syncLlmCausalVisibility);
  if (ttsProvEl) ttsProvEl.addEventListener("change", syncTtsCausalVisibility);
  if (ttsSlotEl) ttsSlotEl.addEventListener("change", syncTtsCausalVisibility);

  function updateByokModelHint() {
    if (!byokModelRow || !llmProviderEl || !byokModelHint) return;
    const selectedSlot = findSlotById(llmSlotEl ? llmSlotEl.value : "none");
    const lp = llmProviderEl.value;
    const cred = selectedSlot || savedCredsByProvider[lp];
    if (cred && cred.default_model) {
      byokModelHint.textContent = `${cred.label || lp} 已設定預設模型：${cred.default_model}（模型欄留空時也會自動使用此模型）`;
      setVisible(byokModelRow, true);
    } else {
      byokModelHint.textContent = "";
      setVisible(byokModelRow, false);
    }
  }

  if (llmProviderEl) {
    llmProviderEl.addEventListener("change", updateByokModelHint);
  }
  if (applyByokModelBtn && llmProviderEl && llmModelEl) {
    applyByokModelBtn.addEventListener("click", () => {
      const cred =
        findSlotById(llmSlotEl ? llmSlotEl.value : "none") ||
        savedCredsByProvider[llmProviderEl.value];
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

  let vaultCtrl = null;
  let boxControlsCtrl = null;

  async function initModularPanels() {
    try {
      await Promise.all([
        import("/portal/static/credentials.js?v=7"),
        import("/portal/static/box_controls.js?v=7"),
      ]);
    } catch (err) {
      const msg = `載入設定模組失敗：${(err && err.message) || String(err || "未知錯誤")}`;
      setBanner(statusEl, msg, true);
      setBanner(byokStatus, msg, true);
      return;
    }
    if (typeof globalThis.initCredentialsVault === "function") {
      vaultCtrl = globalThis.initCredentialsVault({
        apiJson,
        setBanner,
        confirmModal,
        onSlotsChanged: (slots) => {
          loadedSlots = Array.isArray(slots) ? slots : [];
          savedCredsByProvider = {};
          for (const c of loadedSlots) savedCredsByProvider[c.provider_id] = c;
          syncAllCausalVisibility();
        },
      });
      if (vaultCtrl) await vaultCtrl.loadSlots();
    }
    if (typeof globalThis.initBoxControls === "function") {
      boxControlsCtrl = globalThis.initBoxControls({ apiJson, setBanner });
    }
    if (selectEl && selectEl.value) {
      await loadDeviceSettings(selectEl.value);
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
        if (provEl) {
          provEl.value = parsed.providerId;
          provEl.dispatchEvent(new Event("change"));
        }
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

  if (previewBtn && previewAudio) {
    previewBtn.addEventListener("click", async () => {
      const ttsProvVal = ttsProvEl ? ttsProvEl.value : "sherpa_local";
      const isCloudVoice = ttsProvVal !== "sherpa_local" && ttsProvVal !== "auto";
      const voice = isCloudVoice ? getSelectedVoice() : (getSelectedVoice() || "Kore");
      if (!voice) {
        if (previewStatus) previewStatus.textContent = "請先選擇或輸入 TTS 音色名稱。";
        return;
      }
      const speedVal = Number(document.getElementById("tts_speed").value || 1.0);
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
      const llmSlotEl = document.getElementById("llm_slot_id");
      if (llmSlotEl) llmSlotEl.value = s.llm_slot_id || "none";
      const ttsProvEl = document.getElementById("tts_provider");
      if (ttsProvEl) ttsProvEl.value = s.tts_provider || "sherpa_local";
      const ttsSlotEl = document.getElementById("tts_slot_id");
      if (ttsSlotEl) ttsSlotEl.value = s.tts_slot_id || "none";
      syncVoiceControls(s.tts_voice || "Kore");
      document.getElementById("tts_speed").value = s.tts_speed ?? 1.0;
      if (llmProviderEl) llmProviderEl.value = s.llm_provider || "auto";
      if (llmModelEl) llmModelEl.value = s.llm_model || "";
      document.getElementById("default_county").value = s.default_county || "臺北市";
      document.getElementById("system_prompt").value = s.system_prompt || "";
      document.getElementById("save_history").checked = Boolean(s.save_history);
      const maxHistEl = document.getElementById("max_history_turns");
      if (maxHistEl) maxHistEl.value = s.max_history_turns ?? 10;
      const locEl = document.getElementById("locale");
      if (locEl) locEl.value = s.locale || "zh-TW";
      const clkEl = document.getElementById("clock_24h");
      if (clkEl) clkEl.checked = s.clock_24h !== false;
      const zctl = s.zero_ai_controls || {};
      document.querySelectorAll("[data-zai-key]").forEach((cb) => {
        const k = cb.getAttribute("data-zai-key");
        if (k) cb.checked = zctl[k] !== false;
      });
      const dnd = s.dnd_config || {};
      const dndEn = document.getElementById("dnd_enabled");
      const dndSt = document.getElementById("dnd_start_hhmm");
      const dndEd = document.getElementById("dnd_end_hhmm");
      if (dndEn) dndEn.checked = Boolean(dnd.enabled);
      if (dndSt) dndSt.value = dnd.start_hhmm || "23:00";
      if (dndEd) dndEd.value = dnd.end_hhmm || "07:00";

      if (data.routing) {
        renderRoutingSummary(data.routing);
      }
      syncAllCausalVisibility();
      if (boxControlsCtrl) {
        await boxControlsCtrl.loadForDevice(devid);
      }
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
    const llmSlotEl = document.getElementById("llm_slot_id");
    const ttsSlotEl = document.getElementById("tts_slot_id");
    const maxHistEl = document.getElementById("max_history_turns");
    const locEl = document.getElementById("locale");
    const clkEl = document.getElementById("clock_24h");
    const chosenVoice = getSelectedVoice() || "Kore";
    const spdNum = Number(document.getElementById("tts_speed").value);
    if (!Number.isFinite(spdNum) || spdNum < 0.5 || spdNum > 2.0) {
      setBanner(statusEl, "語速倍率須介於 0.5 與 2.0 之間。", true);
      return;
    }
    const zeroAiControls = {};
    document.querySelectorAll("[data-zai-key]").forEach((cb) => {
      const k = cb.getAttribute("data-zai-key");
      if (k) zeroAiControls[k] = Boolean(cb.checked);
    });
    const dndEn = document.getElementById("dnd_enabled");
    const dndSt = document.getElementById("dnd_start_hhmm");
    const dndEd = document.getElementById("dnd_end_hhmm");
    const payload = {
      nickname: document.getElementById("nickname").value,
      llm_slot_id: llmSlotEl ? llmSlotEl.value : "none",
      tts_provider: ttsProvEl ? ttsProvEl.value : "sherpa_local",
      tts_slot_id: ttsSlotEl ? ttsSlotEl.value : "none",
      tts_voice: chosenVoice,
      tts_speed: Number(document.getElementById("tts_speed").value),
      llm_provider: llmProviderEl ? llmProviderEl.value : "auto",
      llm_model: llmModelEl ? llmModelEl.value : "",
      default_county: document.getElementById("default_county").value,
      system_prompt: document.getElementById("system_prompt").value,
      save_history: document.getElementById("save_history").checked,
      max_history_turns: maxHistEl ? Number(maxHistEl.value) : 10,
      locale: locEl ? locEl.value : "zh-TW",
      clock_24h: clkEl ? Boolean(clkEl.checked) : true,
      zero_ai_controls: zeroAiControls,
      dnd_config: {
        enabled: dndEn ? Boolean(dndEn.checked) : false,
        start_hhmm: dndSt ? dndSt.value : "23:00",
        end_hhmm: dndEd ? dndEd.value : "07:00",
      },
    };
    try {
      const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      if (res.routing) {
        renderRoutingSummary(res.routing);
      }
      let msg = "設定已儲存並即時生效（無需重啟服務）。";
      if (res.mqtt_push) {
        msg += res.mqtt_push.pushed ? "勿擾設定已同步推播至音箱。" : "勿擾設定已儲存（音箱目前 MQTT 離線）。";
      }
      setBanner(statusEl, msg);
    } catch (err) {
      setBanner(statusEl, err.message || "儲存設定失敗", true);
    }
  });

  syncAllCausalVisibility();
  initModularPanels();
}

function surfaceImportError(statusIds, scriptLabel, err) {
  const msg = `載入頁面腳本失敗（${scriptLabel}）：${(err && err.message) || String(err || "未知錯誤")}`;
  for (const id of statusIds) {
    const el = document.getElementById(id);
    if (el) {
      if (globalThis.BaoPortalCommon && typeof globalThis.BaoPortalCommon.setBanner === "function") {
        globalThis.BaoPortalCommon.setBanner(el, msg, true);
      } else {
        el.textContent = msg;
        el.className = "status-banner err";
      }
      return;
    }
  }
  const container = document.querySelector("main.container") || document.body;
  if (container && typeof document.createElement === "function") {
    const banner = document.createElement("div");
    banner.className = "status-banner err";
    banner.textContent = msg;
    if (typeof container.prepend === "function") container.prepend(banner);
    else container.appendChild(banner);
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  try {
    await import("/portal/static/portal_common.js?v=7");
  } catch (err) {
    surfaceImportError(["settings-status", "media-status", "users-status", "ytlite-status", "dashboard-status"], "portal_common.js", err);
    return;
  }
  const common = globalThis.BaoPortalCommon;
  common.bindLogout();
  const page = document.body.getAttribute("data-page") || "";
  if (page === "login") common.initLoginPage();
  else if (page === "register") common.initRegisterPage();
  else if (page === "dashboard") common.initDashboardPage();
  else if (page === "settings") initSettingsPage();
  else if (page === "history") common.initHistoryPage();
  else if (page === "ytlite") {
    import("/portal/static/ytlite.js?v=7")
      .then(() => {
        if (typeof globalThis.initYtlitePage === "function") {
          globalThis.initYtlitePage({ apiJson, setBanner, confirmModal, withButtonBusy });
        } else {
          surfaceImportError(["ytlite-status"], "ytlite.js", new Error("initYtlitePage unavailable"));
        }
      })
      .catch((err) => surfaceImportError(["ytlite-status"], "ytlite.js", err));
  } else if (page === "users") {
    import("/portal/static/users.js?v=7")
      .then(() => {
        if (typeof globalThis.initUsersPage === "function") {
          globalThis.initUsersPage({ apiJson, setBanner, confirmModal, withButtonBusy });
        } else {
          surfaceImportError(["users-status"], "users.js", new Error("initUsersPage unavailable"));
        }
      })
      .catch((err) => surfaceImportError(["users-status"], "users.js", err));
  } else if (page === "media") {
    import("/portal/static/media_prefs.js?v=7")
      .then(() => {
        if (typeof globalThis.initMediaPage === "function") {
          globalThis.initMediaPage({ apiJson, setBanner, confirmModal, withButtonBusy });
        } else {
          surfaceImportError(["media-status", "mc-inline-status"], "media_prefs.js", new Error("initMediaPage unavailable"));
        }
      })
      .catch((err) => surfaceImportError(["media-status", "mc-inline-status"], "media_prefs.js", err));
  }
});
