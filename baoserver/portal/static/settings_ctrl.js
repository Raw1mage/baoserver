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

  const llmTargetHint = document.getElementById("llm-target-device-hint");
  const lifecycleStatusEl = document.getElementById("box-lifecycle-status");
  const lifecycleActionsEl = document.getElementById("box-lifecycle-actions");

  let loadedSlots = [];
  let lastPreviewObjectUrl = "";
  let vaultCtrl = null;
  let dirtyCtrl = null;
  const activeTransferCodes = new Map();

  function setVisible(node, visible) {
    if (!node) return;
    node.hidden = !visible;
    if (visible) node.classList.remove("hidden"); else node.classList.add("hidden");
  }
  function isPresetVoice(val) { return Boolean(voiceSelect && val && Array.from(voiceSelect.options).some((o) => o.value !== "__custom__" && o.value === val)); }
  function syncVoiceControls(voiceValue) {
    if (!voiceSelect || !voiceCustom) return;
    const clean = String(voiceValue || "Kore").trim() || "Kore";
    if (isPresetVoice(clean)) {
      voiceSelect.value = clean; voiceCustom.value = ""; voiceCustom.className = "hidden section-gap-sm"; voiceCustom.required = false;
    } else {
      voiceSelect.value = "__custom__"; voiceCustom.value = clean; voiceCustom.className = "section-gap-sm"; voiceCustom.required = true;
    }
  }
  const getSelectedVoice = () => (!voiceSelect ? "" : voiceSelect.value === "__custom__" ? (voiceCustom ? voiceCustom.value.trim() : "") : voiceSelect.value);
  if (voiceSelect && voiceCustom) {
    voiceSelect.addEventListener("change", () => {
      const isCustom = voiceSelect.value === "__custom__";
      voiceCustom.className = isCustom ? "section-gap-sm" : "hidden section-gap-sm";
      voiceCustom.required = isCustom;
      if (isCustom) voiceCustom.focus();
    });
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

  function updateTargetDeviceHint() {
    if (!llmTargetHint || !selectEl) return;
    const opt = selectEl.options && selectEl.selectedIndex >= 0 ? selectEl.options[selectEl.selectedIndex] : null;
    const lbl = (opt && opt.textContent) || selectEl.value || "尚未選擇";
    llmTargetHint.textContent = `以下設定僅套用至目前選取的音箱：${lbl}`;
  }

  function mkBtn(cls, label, onClick) {
    const b = Object.assign(document.createElement("button"), { type: "button", className: cls, textContent: label });
    b.addEventListener("click", onClick);
    return b;
  }

  function renderLifecyclePanel(dev) {
    if (!lifecycleActionsEl) return;
    lifecycleActionsEl.replaceChildren();
    if (!dev || !dev.devid) return;
    if (dev.transfer_active) {
      const box = Object.assign(document.createElement("div"), { className: "transfer-banner" });
      const cached = activeTransferCodes.get(dev.devid);
      const msg = Object.assign(document.createElement("span"), {
        textContent: cached && cached.code
          ? `原地移轉配對碼：${cached.code}（10 分鐘內有效），可於目標帳號輸入或對音箱說「進行配對」。`
          : `原地移轉視窗開放中（有效至 ${dev.transfer_allowed_until || "10 分鐘內"}），對音箱說「進行配對」仍可使用。`,
      });
      box.appendChild(msg);
      if (cached && cached.code) {
        const copyBtn = mkBtn("btn btn-sm", "複製配對碼", async () => {
          if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
            await navigator.clipboard.writeText(cached.code).catch(() => {});
            copyBtn.textContent = "已複製";
          }
        });
        box.appendChild(copyBtn);
      }
      const cancelBtn = mkBtn("btn btn-warn btn-sm", "取消移轉", () => withButtonBusy(cancelBtn, "取消中…", async () => {
        await apiJson(`/api/portal/devices/${encodeURIComponent(dev.devid)}/transfer-window`, { method: "DELETE" });
        activeTransferCodes.delete(dev.devid);
        setBanner(lifecycleStatusEl, `已取消裝置 ${dev.devid} 原地移轉視窗。`);
        await refreshDeviceStatus(dev.devid);
      }));
      box.appendChild(cancelBtn);
      lifecycleActionsEl.appendChild(box);
    }
    const row = Object.assign(document.createElement("div"), { className: "actions section-gap-sm" });
    const txBtn = mkBtn("btn btn-sm", "開放原地重新配對（10 分鐘）", () => withButtonBusy(txBtn, "開放中…", async () => {
      try {
        const res = await apiJson(`/api/portal/devices/${encodeURIComponent(dev.devid)}/transfer-window`, { method: "POST", body: { ttl_s: 600 } });
        if (res.transfer_code) activeTransferCodes.set(dev.devid, { code: String(res.transfer_code) });
        setBanner(lifecycleStatusEl, res.transfer_code ? `已開放原地移轉（配對碼：${res.transfer_code}）。` : "已開放原地移轉視窗。");
        await refreshDeviceStatus(dev.devid);
      } catch (err) {
        setBanner(lifecycleStatusEl, (err && err.message) || "開放原地移轉失敗", true);
      }
    }));
    const unbindBtn = mkBtn("btn btn-danger btn-sm", "解除綁定", async () => {
      if (!await confirmModal("解除綁定音箱", `確定要解除綁定這台音箱（${dev.nickname || dev.devid}）嗎？解除後可重新透過語音配對綁定至其他帳號。`)) return;
      await withButtonBusy(unbindBtn, "解除中…", async () => {
        try {
          await apiJson(`/api/portal/devices/${encodeURIComponent(dev.devid)}/unbind`, { method: "POST", body: {} });
          activeTransferCodes.delete(dev.devid);
          setBanner(statusEl, `已解除綁定 ${dev.nickname || dev.devid}。`);
          if (typeof window !== "undefined" && window.location && typeof window.location.reload === "function") window.location.reload();
        } catch (err) {
          setBanner(lifecycleStatusEl, (err && err.message) || "解除綁定失敗", true);
        }
      });
    });
    row.appendChild(txBtn);
    row.appendChild(unbindBtn);
    lifecycleActionsEl.appendChild(row);
  }

  async function refreshDeviceStatus(devid) {
    if (!devid || !lifecycleActionsEl) return;
    try {
      const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/status`);
      renderLifecyclePanel(res && res.device);
    } catch (_) {
      renderLifecyclePanel({ devid });
    }
  }

  function findSlotById(slotId) { return (!slotId || slotId === "none" ? null : loadedSlots.find((s) => s.slot_id === slotId) || null); }
  function updateByokModelHint() {
    if (!byokModelRow || !byokModelHint) return;
    const slot = findSlotById(llmSlotEl ? llmSlotEl.value : "none");
    byokModelHint.textContent = slot && slot.default_model ? `${slot.label || slot.provider_kind || "AI"} 已設定預設模型：${slot.default_model}（模型欄留空時也會自動使用此模型）` : "";
    setVisible(byokModelRow, Boolean(slot && slot.default_model));
  }
  const syncZeroAiCausalVisibility = () => { if (clock24hWrap && clockCheckbox) setVisible(clock24hWrap, Boolean(clockCheckbox.checked)); };
  function syncLlmCausalVisibility() {
    const active = Boolean(findSlotById(llmSlotEl ? llmSlotEl.value : "none"));
    setVisible(llmDependentFields, active); setVisible(llmDisabledNotice, !active); updateByokModelHint();
  }
  function syncTtsCausalVisibility() {
    const prov = ttsProvEl ? ttsProvEl.value : "sherpa_local";
    if (prov === "sherpa_local" || prov === "auto") {
      setVisible(ttsLocalNotice, true); setVisible(ttsSlotGroup, false); setVisible(ttsSlotRequiredNotice, false); setVisible(ttsCloudVoiceGroup, false);
      return;
    }
    setVisible(ttsLocalNotice, false); setVisible(ttsSlotGroup, true);
    const valid = Boolean(findSlotById(ttsSlotEl ? ttsSlotEl.value : "none"));
    setVisible(ttsCloudVoiceGroup, valid); setVisible(ttsSlotRequiredNotice, !valid);
  }
  const syncAllCausalVisibility = () => { syncZeroAiCausalVisibility(); syncLlmCausalVisibility(); syncTtsCausalVisibility(); };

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
        import("/portal/static/curl_parser.js?v=33"),
        import("/portal/static/credentials.js?v=33"),
        import("/portal/static/settings_dirty.js?v=33"),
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
    updateTargetDeviceHint();
    try {
      const data = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`);
      const s = data.settings || {};
      if (dirtyCtrl) dirtyCtrl.applySettingsToDom(s);
      else syncVoiceControls(s.tts_voice || "Kore");
      syncAllCausalVisibility();
      if (dirtyCtrl) dirtyCtrl.captureBaseline();
      await refreshDeviceStatus(devid);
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
    if (Object.prototype.hasOwnProperty.call(payload, "tts_speed") && (!Number.isFinite(payload.tts_speed) || payload.tts_speed < 0.5 || payload.tts_speed > 2.0)) {
      setBanner(statusEl, "語速倍率須介於 0.5 與 2.0 之間。", true);
      return;
    }
    await withButtonBusy(saveBtn, "儲存中…", async () => {
      try {
        await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`, { method: "PATCH", body: JSON.stringify(payload) });
        setBanner(statusEl, "設定已儲存並即時生效（無需重啟服務）。");
        dirtyCtrl.captureBaseline();
      } catch (err) {
        setBanner(statusEl, err.message || "儲存設定失敗", true);
      }
    });
  });

  let agentsLoaded = false;
  async function ensureAgentsMounted() {
    if (agentsLoaded) return;
    agentsLoaded = true;
    try {
      await import("/portal/static/agents.js?v=33");
      if (typeof globalThis.initAgentsPage === "function") {
        globalThis.initAgentsPage({ apiJson, setBanner, confirmModal, withButtonBusy });
      }
    } catch (err) {
      agentsLoaded = false;
      setBanner(statusEl, `載入 AI 代理模組失敗：${(err && err.message) || "未知錯誤"}`, true);
    }
  }

  function applySettingsTab(sec, pushUrl = false) {
    const clean = sec === "ai" || sec === "agents" ? sec : "box";
    const boxSec = document.getElementById("settings-section-box");
    const aiSec = document.getElementById("settings-section-ai");
    const agSec = document.getElementById("settings-section-agents");
    if (boxSec) setVisible(boxSec, clean === "box");
    if (aiSec) setVisible(aiSec, clean === "ai");
    if (agSec) setVisible(agSec, clean === "agents");
    if (form) setVisible(form, clean !== "agents");
    if (typeof document.querySelectorAll === "function") {
      document.querySelectorAll("#settings-tabs .portal-tab-btn").forEach((btn) => {
        const active = btn.getAttribute("data-settings-tab") === clean;
        btn.setAttribute("aria-selected", active ? "true" : "false");
        btn.setAttribute("tabindex", active ? "0" : "-1");
      });
    }
    if (pushUrl && typeof window !== "undefined" && window.history && typeof window.history.replaceState === "function") {
      window.history.replaceState(null, "", clean === "box" ? "/portal/settings" : `/portal/settings?section=${clean}`);
    }
    if (clean === "agents") ensureAgentsMounted();
    if (typeof window !== "undefined" && typeof window.scrollTo === "function") {
      window.scrollTo(0, 0);
      if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => window.scrollTo(0, 0));
      if (typeof setTimeout === "function") setTimeout(() => window.scrollTo(0, 0), 0);
    }
  }

  function syncSettingsSection() {
    const hash = (typeof window !== "undefined" && window.location && window.location.hash) || "";
    if ((hash === "#box-mqtt-remote-card" || hash === "#panel-mqtt" || hash === "#box-alarms-timers-card") && typeof window !== "undefined" && window.location && typeof window.location.replace === "function") {
      window.location.replace("/portal/alarms");
      return;
    }
    const search = (typeof window !== "undefined" && window.location && window.location.search) || "";
    let target = "box";
    if (search.includes("section=agents") || hash === "#agents") target = "agents";
    else if (search.includes("section=ai") || hash === "#ai" || hash === "#byok-card" || hash === "#panel-llm") target = "ai";
    applySettingsTab(target, false);
    if (hash === "#byok-card" || hash === "#panel-llm") {
      const det = document.getElementById("legacy-manual-api-details");
      if (det) det.open = true;
    }
  }

  if (typeof document.querySelectorAll === "function") {
    const tabs = Array.from(document.querySelectorAll("#settings-tabs .portal-tab-btn") || []);
    tabs.forEach((btn, idx) => {
      btn.addEventListener("click", () => applySettingsTab(btn.getAttribute("data-settings-tab") || "box", true));
      btn.addEventListener("keydown", (ev) => {
        const next = ev.key === "ArrowRight" ? (idx + 1) % tabs.length : ev.key === "ArrowLeft" ? (idx - 1 + tabs.length) % tabs.length : -1;
        if (next >= 0) { ev.preventDefault(); tabs[next].click(); if (typeof tabs[next].focus === "function") tabs[next].focus(); }
      });
    });
  }
  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("hashchange", syncSettingsSection);
  }
  syncSettingsSection();
  syncAllCausalVisibility();
  initModularPanels();
}

globalThis.initSettingsPage = initSettingsPage;
