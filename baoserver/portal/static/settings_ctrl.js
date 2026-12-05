/* Flat 1-level settings & BYOK voice preview controller extracted from app.js (A63). */
function initSettingsPage() {
  const common = globalThis.BaoPortalCommon;
  const getCsrfToken = () => common.getCsrfToken();
  const setBanner = (el, msg, isErr = false) => common.setBanner(el, msg, isErr);
  const apiJson = (url, opts) => common.apiJson(url, opts);
  const confirmModal = (t, m) => common.confirmModal(t, m);
  const withButtonBusy = (btn, txt, fn) => common.withButtonBusy(btn, txt, fn);

  const form = document.getElementById("settings-form");
  const selectEl = document.getElementById("device-select");
  const statusEl = document.getElementById("settings-status");
  const byokStatus = document.getElementById("byok-status");
  const voiceSelect = document.getElementById("tts_voice_select");
  const voiceCustom = document.getElementById("tts_voice_custom");
  const previewText = document.getElementById("tts_preview_text");
  const previewBtn = document.getElementById("tts-preview-btn");
  const previewStatus = document.getElementById("tts-preview-status");
  const previewAudio = document.getElementById("tts-preview-audio");

  const llmModelEl = document.getElementById("llm_model");
  const byokModelRow = document.getElementById("llm-model-byok-row");
  const byokModelHint = document.getElementById("llm-model-byok-hint");
  const applyByokModelBtn = document.getElementById("apply-byok-model-btn");
  const curlInput = document.getElementById("byok_curl_input");
  const curlParseBtn = document.getElementById("byok-curl-parse-btn");

  const routingAccountBadge = document.getElementById("routing-account-badge");
  const routingLlmBadge = document.getElementById("routing-llm-badge");
  const routingLlmSource = document.getElementById("routing-llm-source");
  const routingLlmModel = document.getElementById("routing-llm-model");
  const routingTtsBadge = document.getElementById("routing-tts-badge");
  const routingTtsSource = document.getElementById("routing-tts-source");
  const routingTtsVoice = document.getElementById("routing-tts-voice");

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

  let loadedSlots = [];
  let lastPreviewObjectUrl = "";
  let vaultCtrl = null;
  let boxControlsCtrl = null;
  let dirtyCtrl = null;

  function setVisible(node, visible) {
    if (!node) return;
    node.hidden = !visible;
    if (visible) node.classList.remove("hidden");
    else node.classList.add("hidden");
  }

  function isPresetVoice(val) {
    if (!voiceSelect || !val) return false;
    return Array.from(voiceSelect.options).some((opt) => opt.value !== "__custom__" && opt.value === val);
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
    return voiceSelect.value === "__custom__" ? (voiceCustom ? voiceCustom.value.trim() : "") : voiceSelect.value;
  }

  if (voiceSelect && voiceCustom) {
    voiceSelect.addEventListener("change", () => {
      const isCustom = voiceSelect.value === "__custom__";
      voiceCustom.className = isCustom ? "section-gap-sm" : "hidden section-gap-sm";
      voiceCustom.required = isCustom;
      if (isCustom) voiceCustom.focus();
    });
  }

  function applyRoutingBadge(badgeEl, source) {
    if (!badgeEl) return;
    const map = {
      zero_ai: ["badge badge-off", "Zero-AI 純本機"],
      sherpa_local: ["badge badge-ok", "Sherpa 離線 TTS"],
      host_cmsgw: ["badge badge-ok", "Host cmsgw"],
      blocked_byok_required: ["badge badge-warn", "未設定金鑰（已阻斷）"],
    };
    const byok = source === "byok" || source === "byok_gemini_ai_studio" || source === "slot";
    const [cls, txt] = byok ? ["badge badge-byok", "Vault 自備槽位"] : (map[source] || ["badge badge-off", source || "未知"]);
    badgeEl.className = cls;
    badgeEl.textContent = txt;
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
    if (routingLlmSource) routingLlmSource.textContent = llm.account_label || "尚未讀取 LLM 路由資訊";
    if (routingLlmModel) {
      routingLlmModel.textContent = llm.model ? `目前模型：${llm.model}（Provider: ${llm.provider_id || "-"}）` : `Provider: ${llm.provider_id || "-"}`;
    }
    applyRoutingBadge(routingTtsBadge, tts.source);
    if (routingTtsSource) routingTtsSource.textContent = tts.account_label || "尚未讀取 TTS 路由資訊";
    if (routingTtsVoice) routingTtsVoice.textContent = `音色：${tts.voice || "Kore"} · 語速：${tts.speed ?? 1.0} · 模型：${tts.model || "-"}`;
  }

  function findSlotById(slotId) {
    if (!slotId || slotId === "none") return null;
    return loadedSlots.find((s) => s.slot_id === slotId) || null;
  }

  function updateByokModelHint() {
    if (!byokModelRow || !byokModelHint) return;
    const selectedSlot = findSlotById(llmSlotEl ? llmSlotEl.value : "none");
    if (selectedSlot && selectedSlot.default_model) {
      byokModelHint.textContent = `${selectedSlot.label || selectedSlot.provider_kind || "AI"} 已設定預設模型：${selectedSlot.default_model}（模型欄留空時也會自動使用此模型）`;
      setVisible(byokModelRow, true);
    } else {
      byokModelHint.textContent = "";
      setVisible(byokModelRow, false);
    }
  }

  function syncZeroAiCausalVisibility() {
    if (clock24hWrap && clockCheckbox) setVisible(clock24hWrap, Boolean(clockCheckbox.checked));
  }

  function syncLlmCausalVisibility() {
    const active = Boolean(findSlotById(llmSlotEl ? llmSlotEl.value : "none"));
    setVisible(llmDependentFields, active);
    setVisible(llmDisabledNotice, !active);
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
    const slotValid = Boolean(findSlotById(ttsSlotEl ? ttsSlotEl.value : "none"));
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
  if (applyByokModelBtn && llmModelEl) {
    applyByokModelBtn.addEventListener("click", () => {
      const cred = findSlotById(llmSlotEl ? llmSlotEl.value : "none");
      if (cred && cred.default_model) {
        llmModelEl.value = cred.default_model;
        if (dirtyCtrl) dirtyCtrl.evaluate();
      }
    });
  }

  async function initModularPanels() {
    try {
      await Promise.all([
        import("/portal/static/curl_parser.js?v=31"),
        import("/portal/static/credentials.js?v=31"),
        import("/portal/static/box_alarms_nag_ui.js?v=31"),
        import("/portal/static/box_alarms.js?v=31"),
        import("/portal/static/box_timers.js?v=31"),
        import("/portal/static/box_playback_deck.js?v=31"),
        import("/portal/static/box_controls.js?v=31"),
        import("/portal/static/settings_dirty.js?v=31"),
      ]);
    } catch (err) {
      const msg = `載入設定模組失敗：${(err && err.message) || String(err || "未知錯誤")}`;
      setBanner(statusEl, msg, true);
      setBanner(byokStatus, msg, true);
      return;
    }
    if (typeof globalThis.createSettingsDirtyController === "function" && form) {
      dirtyCtrl = globalThis.createSettingsDirtyController({
        form, actionsEl: document.getElementById("box-settings-actions"), hintEl: document.getElementById("settings-dirty-hint"),
        cancelBtn: document.getElementById("box-settings-cancel-btn"), saveBtn: document.getElementById("box-settings-save-btn"),
        statusEl, selectEl, setVisible, setBanner, getSelectedVoice, syncVoiceControls, syncAllCausalVisibility,
      });
    }
    if (typeof globalThis.initCredentialsVault === "function") {
      vaultCtrl = globalThis.initCredentialsVault({
        apiJson, setBanner, confirmModal, withButtonBusy,
        onSlotsChanged: (slots) => { loadedSlots = Array.isArray(slots) ? slots : []; syncAllCausalVisibility(); },
      });
      if (vaultCtrl) await vaultCtrl.loadSlots();
    }
    if (typeof globalThis.initBoxControls === "function") {
      boxControlsCtrl = globalThis.initBoxControls({
        apiJson, setBanner, withButtonBusy, formatMqttError: common && common.formatMqttError,
      });
    }
    if (selectEl && selectEl.value) await loadDeviceSettings(selectEl.value);
  }

  if (curlParseBtn && curlInput) {
    curlParseBtn.addEventListener("click", () => {
      setBanner(byokStatus, "");
      try {
        const parseFn = globalThis.parseCurlCommand;
        const maskFn = globalThis.maskKeyNotice || (() => "***");
        const parsed = parseFn(curlInput.value);
        const provEl = document.getElementById("byok_provider");
        const urlEl = document.getElementById("byok_base_url");
        const keyEl = document.getElementById("byok_api_key");
        const modelEl = document.getElementById("byok_default_model");
        if (provEl) { provEl.value = parsed.providerId; provEl.dispatchEvent(new Event("change")); }
        if (urlEl) urlEl.value = parsed.baseUrl || "";
        if (keyEl && parsed.apiKey) keyEl.value = parsed.apiKey;
        if (modelEl && parsed.model) modelEl.value = parsed.model;
        curlInput.value = "";
        const summary = [`提供者: ${parsed.providerId}`, `URL: ${parsed.baseUrl || "(預設)"}`, `金鑰: ${maskFn(parsed.apiKey)}`];
        if (parsed.model) summary.push(`預設模型: ${parsed.model}`);
        setBanner(byokStatus, `已在本機解析並清除原始指令（${summary.join(" · ")}）。請確認後儲存或測試連線。`);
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
      const speedVal = Number((document.getElementById("tts_speed") || {}).value || 1.0);
      const devid = selectEl ? selectEl.value : "";
      const txt = previewText ? previewText.value.trim() : "";
      if (previewStatus) { previewStatus.className = "muted"; previewStatus.textContent = `正在以 ${voice} 合成試聽音訊…`; }
      await withButtonBusy(previewBtn, "合成試聽中…", async () => {
        try {
          const resp = await fetch("/api/portal/tts/preview", {
            method: "POST", credentials: "same-origin",
            headers: { "Content-Type": "application/json", "X-CSRF-Token": getCsrfToken() },
            body: JSON.stringify({ devid, voice, speed: speedVal, tts_provider: ttsProvEl ? ttsProvEl.value : "auto", tts_slot_id: ttsSlotEl ? ttsSlotEl.value : "none", text: txt }),
          });
          if (!resp.ok) {
            const errPayload = await resp.json().catch(() => ({}));
            throw new Error((errPayload.error && errPayload.error.message) || `試聽失敗 (HTTP ${resp.status})`);
          }
          const rawCt = (resp.headers && resp.headers.get("Content-Type")) || "audio/wav";
          const mime = rawCt.split(";")[0].trim() || "audio/wav";
          const blob = typeof resp.arrayBuffer === "function"
            ? new Blob([await resp.arrayBuffer()], { type: mime })
            : await resp.blob();
          if (typeof previewAudio.pause === "function") previewAudio.pause();
          if (lastPreviewObjectUrl) URL.revokeObjectURL(lastPreviewObjectUrl);
          lastPreviewObjectUrl = URL.createObjectURL(blob);
          previewAudio.onerror = () => {
            if (previewStatus) { previewStatus.className = "status-banner err"; previewStatus.textContent = "瀏覽器無法解碼此試聽音訊格式，請檢查語音服務設定。"; }
          };
          previewAudio.src = lastPreviewObjectUrl;
          previewAudio.className = "preview-audio";
          previewAudio.play().catch(() => {});
          if (previewStatus) { previewStatus.className = "status-banner ok"; previewStatus.textContent = `試聽就緒：${voice}（可點擊播放鍵重聽）`; }
        } catch (err) {
          if (previewStatus) { previewStatus.className = "status-banner err"; previewStatus.textContent = err.message || "音色試聽失敗"; }
        }
      });
    });
  }

  if (!form || !selectEl) return;

  async function loadDeviceSettings(devid) {
    if (!devid) return;
    setBanner(statusEl, "");
    try {
      const data = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`);
      const s = data.settings || {};
      if (dirtyCtrl) dirtyCtrl.applySettingsToDom(s);
      else syncVoiceControls(s.tts_voice || "Kore");
      if (data.routing) renderRoutingSummary(data.routing);
      syncAllCausalVisibility();
      if (dirtyCtrl) dirtyCtrl.captureBaseline();
      if (boxControlsCtrl) await boxControlsCtrl.loadForDevice(devid);
    } catch (err) {
      setBanner(statusEl, err.message || "讀取設定失敗", true);
    }
  }

  selectEl.addEventListener("change", () => loadDeviceSettings(selectEl.value));
  const saveBtn = document.getElementById("box-settings-save-btn") || form.querySelector('button[type="submit"]');
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const devid = selectEl.value;
    if (!devid || !dirtyCtrl) return;
    setBanner(statusEl, "");
    const payload = dirtyCtrl.readFormPayload();
    if (!Number.isFinite(payload.tts_speed) || payload.tts_speed < 0.5 || payload.tts_speed > 2.0) {
      setBanner(statusEl, "語速倍率須介於 0.5 與 2.0 之間。", true);
      return;
    }
    await withButtonBusy(saveBtn, "儲存中…", async () => {
      try {
        const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`, { method: "PATCH", body: JSON.stringify(payload) });
        if (res.routing) renderRoutingSummary(res.routing);
        let msg = "設定已儲存並即時生效（無需重啟服務）。";
        if (res.mqtt_push) msg += res.mqtt_push.pushed ? "勿擾設定已同步推播至音箱。" : "勿擾設定已儲存（音箱目前 MQTT 離線）。";
        setBanner(statusEl, msg);
        dirtyCtrl.captureBaseline();
      } catch (err) {
        setBanner(statusEl, err.message || "儲存設定失敗", true);
      }
    });
  });

  function syncSettingsSection() {
    const boxSec = document.getElementById("settings-section-box");
    const aiSec = document.getElementById("settings-section-ai");
    if (!boxSec || !aiSec) return;
    const search = (typeof window !== "undefined" && window.location && window.location.search) || "";
    const hash = (typeof window !== "undefined" && window.location && window.location.hash) || "";
    const isAi = search.includes("section=ai") || hash === "#byok-card" || hash === "#panel-llm";
    setVisible(boxSec, !isAi);
    setVisible(aiSec, isAi);
    if (hash === "#byok-card" || hash === "#panel-llm") {
      const det = document.getElementById("legacy-manual-api-details");
      if (det) det.open = true;
    }
  }

  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("hashchange", syncSettingsSection);
  }
  syncSettingsSection();
  syncAllCausalVisibility();
  initModularPanels();
}

globalThis.initSettingsPage = initSettingsPage;
