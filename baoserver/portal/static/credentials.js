// Layer 3 Multi-Slot Encrypted Vault UI controller (pure DOM APIs, zero HTML sinks, zero inline style=).
(function () {
  const OAUTH_ERR_MESSAGES = {
    OAUTH_NOT_CONFIGURED: "此主機尚未設定 Google OAuth 用戶端，請聯繫管理員設定後再試。",
    OAUTH_STATE_INVALID: "Google 授權狀態無效或已過期，請重新點擊「連結 Google 帳號」。",
    OAUTH_STATE_EXPIRED: "Google 授權流程已逾時（10 分鐘），請重新操作。",
    OAUTH_ACCESS_DENIED: "您已取消 Google 帳號授權，未建立或變更任何連線。",
    OAUTH_REFRESH_TOKEN_MISSING: "Google 未回傳長期授權憑證（refresh_token），請於授權畫面確認同意離線存取後再試。",
    OAUTH_EXCHANGE_FAILED: "向 Google 交換授權權杖失敗，請稍後再試。",
    OAUTH_TOKEN_REVOKED: "Google 授權已遭撤銷或過期，請點擊「重新授權」恢復連線。",
    OAUTH_PROJECT_REQUIRED: "此 Vertex AI 槽位尚未選定 GCP 專案，請先在槽位卡片選擇專案。",
  };
  const PROJECT_BANNERS = {
    none: "這個 Google 帳號下沒有可用的 GCP 專案，請先在 Google Cloud 建立專案後再重新整理。",
    pick: "已完成 Google 授權，請在 Vertex AI 槽位卡片選擇要使用的 GCP 專案。",
    error: "已完成 Google 授權，但專案清單載入失敗，請在 Vertex AI 槽位卡片按「重試」。",
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function setVis(node, show) {
    if (!node) return;
    node.hidden = !show;
    if (node.classList) {
      if (show) node.classList.remove("hidden");
      else node.classList.add("hidden");
    }
  }

  function makeField(id, labelText, inputTag, attrs) {
    const wrap = el("div", "field");
    const lbl = el("label", null, labelText);
    lbl.setAttribute("for", id);
    const inp = document.createElement(inputTag);
    inp.id = id;
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (k === "options" && Array.isArray(v)) {
          for (const opt of v) {
            const o = document.createElement("option");
            o.value = opt[0];
            o.textContent = opt[1];
            inp.appendChild(o);
          }
        } else if (k === "value") {
          inp.value = v === undefined || v === null ? "" : String(v);
        } else if (k === "required") {
          if (v) inp.required = true;
        } else {
          inp.setAttribute(k, v);
        }
      }
    }
    wrap.appendChild(lbl);
    wrap.appendChild(inp);
    return { wrap, inp };
  }

  function buildEditFieldDefs(slot) {
    const kind = slot.provider_kind || slot.provider_id || "";
    if (kind === "vertex_oauth") {
      return [
        { key: "label", label: "連線名稱", tag: "input", attrs: { type: "text", maxlength: "64", required: true, value: slot.label || "" } },
        { key: "default_model", label: "預設模型（選填）", tag: "input", attrs: { type: "text", maxlength: "128", value: slot.default_model || "", placeholder: "例如：gemini-2.5-flash" } },
        { key: "gcp_project", label: "GCP 專案", tag: "select", projectSelect: true, attrs: { value: slot.gcp_project || "", options: [[slot.gcp_project || "", slot.gcp_project || "（尚未選定）"]] } },
        { key: "gcp_location", label: "GCP Location", tag: "input", attrs: { type: "text", maxlength: "64", value: slot.gcp_location || "us-central1", placeholder: "us-central1" } },
      ];
    }
    if (kind === "gemini_ai_studio") {
      return [
        { key: "label", label: "連線名稱", tag: "input", attrs: { type: "text", maxlength: "64", required: true, value: slot.label || "" } },
        { key: "default_model", label: "預設模型（選填）", tag: "input", attrs: { type: "text", maxlength: "128", value: slot.default_model || "", placeholder: "例如：gemini-2.5-flash" } },
        { key: "api_key", label: "新的 API 金鑰（選填）", tag: "input", secret: true, attrs: { type: "password", autocomplete: "off", value: "", placeholder: "留空則保留現有加密金鑰" } },
      ];
    }
    if (kind === "openai" || kind === "openai_compat") {
      return [
        { key: "label", label: "連線名稱", tag: "input", attrs: { type: "text", maxlength: "64", required: true, value: slot.label || "" } },
        { key: "default_model", label: "預設模型（選填）", tag: "input", attrs: { type: "text", maxlength: "128", value: slot.default_model || "", placeholder: "例如：gpt-4o-mini" } },
        { key: "base_url", label: "自訂網址 Base URL", tag: "input", attrs: { type: "url", required: kind === "openai_compat", value: slot.base_url || "", placeholder: kind === "openai_compat" ? "https://.../v1" : "留空使用 OpenAI 官方" } },
        { key: "api_key", label: "新的 API 金鑰（選填）", tag: "input", secret: true, attrs: { type: "password", autocomplete: "off", value: "", placeholder: "留空則保留現有加密金鑰" } },
      ];
    }
    if (kind === "gcp_vertex") {
      return [
        { key: "label", label: "連線名稱", tag: "input", attrs: { type: "text", maxlength: "64", required: true, value: slot.label || "" } },
        { key: "default_model", label: "預設模型（選填）", tag: "input", attrs: { type: "text", maxlength: "128", value: slot.default_model || "", placeholder: "例如：gemini-2.5-flash" } },
        { key: "gcp_project", label: "GCP Project ID", tag: "input", attrs: { type: "text", maxlength: "128", required: true, value: slot.gcp_project || "" } },
        { key: "gcp_location", label: "GCP Location", tag: "input", attrs: { type: "text", maxlength: "64", value: slot.gcp_location || "us-central1", placeholder: "us-central1" } },
        { key: "sa_json", label: "新的 Service Account JSON（選填）", tag: "textarea", secret: true, attrs: { rows: "3", value: "", placeholder: "留空則保留現有加密金鑰" } },
      ];
    }
    return [
      { key: "label", label: "連線名稱", tag: "input", attrs: { type: "text", maxlength: "64", required: true, value: slot.label || "" } },
      { key: "base_url", label: "Base URL", tag: "input", attrs: { type: "url", required: true, value: slot.base_url || "" } },
      { key: "default_model", label: "預設模型（選填）", tag: "input", attrs: { type: "text", maxlength: "128", value: slot.default_model || "" } },
      { key: "client_id", label: "cmsgw Client ID", tag: "input", attrs: { type: "text", maxlength: "64", required: true, value: slot.client_id || "" } },
      { key: "account_mode", label: "cmsgw 帳號模式", tag: "select", attrs: { value: slot.account_mode || "pinned", options: [["pinned", "pinned · 指定固定帳號"], ["gemini_cli_pool", "gemini_cli_pool · 共用帳號池 (Opt-in)"]] } },
      { key: "pinned_account_id", label: "Pinned Account ID", tag: "input", attrs: { type: "text", value: slot.pinned_account_id || "" } },
      { key: "auth_mode", label: "cmsgw 認證方式", tag: "select", attrs: { value: slot.auth_mode || "ed25519", options: [["ed25519", "Ed25519 私鑰 PEM"], ["bearer", "Bearer Token"]] } },
      { key: "ed25519_private_key_pem", label: "新的 Ed25519 私鑰 PEM（選填）", tag: "textarea", secret: true, attrs: { rows: "3", value: "", placeholder: "留空則保留現有加密金鑰" } },
      { key: "bearer_token", label: "新的 Bearer Token（選填）", tag: "input", secret: true, attrs: { type: "password", autocomplete: "off", value: "", placeholder: "留空則保留現有加密金鑰" } },
      { key: "gcp_project", label: "GCP Project ID（選填）", tag: "input", attrs: { type: "text", maxlength: "128", value: slot.gcp_project || "" } },
      { key: "gcp_location", label: "GCP Location（選填）", tag: "input", attrs: { type: "text", maxlength: "64", value: slot.gcp_location || "us-central1" } },
    ];
  }

  globalThis.initCredentialsVault = function initCredentialsVault(deps) {
    const { apiJson, setBanner, confirmModal, withButtonBusy, onSlotsChanged } = deps;
    const runBusy = (btn, busyText, fn) => {
      if (typeof withButtonBusy === "function") return withButtonBusy(btn, busyText, fn);
      const commonBusy = globalThis.BaoPortalCommon && globalThis.BaoPortalCommon.withButtonBusy;
      return typeof commonBusy === "function" ? commonBusy(btn, busyText, fn) : fn();
    };

    const byokList = document.getElementById("byok-list");
    const byokStatus = document.getElementById("byok-status");
    const vaultTabsEl = document.getElementById("vault-tabs");
    const oauthForm = document.getElementById("vault-form-vertex-oauth");
    const oauthLabelEl = document.getElementById("vault_vertex_label");
    const oauthConnectBtn = document.getElementById("vault-oauth-connect-btn");
    const oauthHintEl = document.getElementById("vault-oauth-hint");

    const geminiForm = document.getElementById("vault-form-gemini");
    const geminiKeyEl = document.getElementById("vault_gemini_key");
    const geminiLabelEl = document.getElementById("vault_gemini_label");
    const geminiSaveBtn = document.getElementById("vault-gemini-save-btn");
    const geminiTestBtn = document.getElementById("vault-gemini-test-btn");

    const openaiForm = document.getElementById("vault-form-openai");
    const openaiKeyEl = document.getElementById("vault_openai_key");
    const openaiLabelEl = document.getElementById("vault_openai_label");
    const openaiBaseUrlEl = document.getElementById("vault_openai_base_url");
    const openaiSaveBtn = document.getElementById("vault-openai-save-btn");
    const openaiTestBtn = document.getElementById("vault-openai-test-btn");

    const advDetails = document.getElementById("vault-advanced-details");
    const byokForm = document.getElementById("byok-form");
    const byokProviderEl = document.getElementById("byok_provider");
    const byokTestBtn = document.getElementById("byok-test-btn");
    const byokSaveBtn =
      document.getElementById("byok-save-btn") ||
      (byokForm && typeof byokForm.querySelector === "function" ? byokForm.querySelector('button[type="submit"]') : null);

    if (!byokList || (!oauthForm && !geminiForm && !openaiForm && !byokForm)) return null;

    const pendingCurlModels = { gemini_ai_studio: "", openai: "" };
    let pickSlotId = "";
    let pickMode = "";
    let autoSlotId = "";
    const picker =
      typeof globalThis.createProjectPicker === "function"
        ? globalThis.createProjectPicker({ apiJson, setBanner, statusEl: byokStatus, onSelected: () => loadSlots() })
        : null;

    function getVaultTabButtons() {
      if (!vaultTabsEl || typeof vaultTabsEl.querySelectorAll !== "function") return [];
      return Array.from(vaultTabsEl.querySelectorAll(".portal-tab-btn") || []);
    }

    function switchVaultTab(targetKey) {
      const buttons = getVaultTabButtons();
      if (!buttons.length) return;
      const common = globalThis.BaoPortalCommon;
      if (common && typeof common.activateTabGroup === "function") {
        common.activateTabGroup(buttons, targetKey, "data-vault-tab", setVis);
        return;
      }
      for (const btn of buttons) {
        const active = btn.getAttribute("data-vault-tab") === targetKey;
        btn.setAttribute("aria-selected", active ? "true" : "false");
        btn.setAttribute("tabindex", active ? "0" : "-1");
        const panelId = btn.getAttribute("aria-controls");
        const panel = panelId ? document.getElementById(panelId) : null;
        if (panel) setVis(panel, active);
      }
    }

    const tabButtons = getVaultTabButtons();
    if (tabButtons.length) {
      const common = globalThis.BaoPortalCommon;
      if (common && typeof common.bindTabGroup === "function") {
        common.bindTabGroup(tabButtons, "data-vault-tab", setVis);
      } else {
        tabButtons.forEach((btn) => {
          btn.addEventListener("click", () => switchVaultTab(btn.getAttribute("data-vault-tab")));
        });
      }
    }

    function syncAdvancedFieldVisibility() {
      if (!byokProviderEl) return;
      const kind = byokProviderEl.value || "cmsgw_relay";
      const isRelay = kind === "cmsgw_relay";
      const authSel = document.getElementById("byok_auth_mode");
      const accSel = document.getElementById("byok_account_mode");
      const useBearer = isRelay && authSel && authSel.value === "bearer";
      const usePinned = isRelay && (!accSel || accSel.value === "pinned");

      setVis(document.getElementById("vault-adv-relay-fields"), isRelay);
      setVis(document.getElementById("vault-adv-gcp-sa-fields"), !isRelay);
      setVis(document.getElementById("byok-pinned-wrap"), usePinned);
      setVis(document.getElementById("byok-pem-wrap"), isRelay && !useBearer);
      setVis(document.getElementById("byok-bearer-wrap"), isRelay && useBearer);
    }

    if (byokProviderEl) {
      byokProviderEl.addEventListener("change", () => {
        if (advDetails) advDetails.open = true;
        syncAdvancedFieldVisibility();
      });
    }
    const advAuthModeEl = document.getElementById("byok_auth_mode");
    const advAccModeEl = document.getElementById("byok_account_mode");
    if (advAuthModeEl) advAuthModeEl.addEventListener("change", syncAdvancedFieldVisibility);
    if (advAccModeEl) advAccModeEl.addEventListener("change", syncAdvancedFieldVisibility);
    syncAdvancedFieldVisibility();

    async function runSlotTest(payload) {
      setBanner(byokStatus, "正在測試憑證槽位…");
      try {
        const res = await apiJson("/api/portal/credentials/test", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        const detail = `${res.provider_id} · ${res.endpoint || "-"} · HTTP ${res.status_code} · ${res.latency_ms} ms${
          res.message ? ` — ${res.message}` : ""
        }`;
        setBanner(byokStatus, detail, !res.ok);
      } catch (err) {
        setBanner(byokStatus, err.message || "連線測試失敗", true);
      }
    }

    async function testAndSaveSlot(payload, btn, clearSecretFn) {
      setBanner(byokStatus, "");
      await runBusy(btn, "測試並儲存中…", async () => {
        setBanner(byokStatus, "正在驗證連線與金鑰，驗證通過後才會儲存…");
        let testRes = null;
        try {
          testRes = await apiJson("/api/portal/credentials/test", {
            method: "POST",
            body: JSON.stringify({ ...payload, inline_only: true }),
          });
        } catch (err) {
          const reason = (err && err.message) || "請確認金鑰與服務設定是否正確";
          setBanner(byokStatus, `連線測試失敗，未儲存金鑰：${reason}`, true);
          return;
        }
        if (!testRes || testRes.ok !== true) {
          const reason =
            (testRes && (testRes.message || testRes.error || testRes.detail)) ||
            "請確認金鑰與服務設定是否正確";
          setBanner(byokStatus, `連線測試失敗，未儲存金鑰：${reason}`, true);
          return;
        }
        try {
          const res = await apiJson("/api/portal/credentials/slots", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          if (typeof clearSecretFn === "function") clearSecretFn();
          const slot = res.slot || {};
          setBanner(byokStatus, `測試通過並已加密儲存「${slot.label || payload.label}」（${slot.key_masked || ""}）。`);
          await loadSlots();
        } catch (err) {
          setBanner(byokStatus, err.message || "連線測試通過，但建立槽位失敗", true);
        }
      });
    }

    async function startGoogleOAuth({ label, slotId, btn }) {
      await runBusy(btn, "前往 Google 授權…", async () => {
        try {
          const res = await apiJson("/api/portal/oauth/google/start", {
            method: "POST",
            body: JSON.stringify({
              label: String(label || "").trim(),
              slot_id: String(slotId || "").trim(),
              return_to: "/portal/settings?section=ai",
            }),
          });
          if (!res || !res.authorize_url) {
            setBanner(byokStatus, "未取得 Google 授權網址，請稍後再試。", true);
            return;
          }
          if (typeof window !== "undefined" && window.location) {
            if (typeof window.location.assign === "function") window.location.assign(res.authorize_url);
            else window.location.href = res.authorize_url;
          }
        } catch (err) {
          const msg = (err && err.code && OAUTH_ERR_MESSAGES[err.code]) || (err && err.message) || "啟動 Google 授權失敗";
          setBanner(byokStatus, msg, true);
        }
      });
    }

    function collectGeminiPayload() {
      const label = (geminiLabelEl ? geminiLabelEl.value : "").trim() || "gemini_ai_studio";
      const model = pendingCurlModels.gemini_ai_studio || "";
      return {
        provider_kind: "gemini_ai_studio",
        provider_id: "gemini_ai_studio",
        label,
        base_url: "",
        default_model: model,
        model,
        api_key: geminiKeyEl ? geminiKeyEl.value : "",
      };
    }

    function collectOpenAiPayload() {
      const rawUrl = (openaiBaseUrlEl ? openaiBaseUrlEl.value : "").trim();
      const norm = rawUrl.replace(/\/+$/, "");
      const isDefaultOpenAi = !norm || norm === "https://api.openai.com/v1" || norm === "https://api.openai.com";
      const kind = isDefaultOpenAi ? "openai" : "openai_compat";
      const label = (openaiLabelEl ? openaiLabelEl.value : "").trim() || kind;
      const model = pendingCurlModels.openai || "";
      return {
        provider_kind: kind,
        provider_id: kind,
        label,
        base_url: isDefaultOpenAi ? "" : norm,
        default_model: model,
        model,
        api_key: openaiKeyEl ? openaiKeyEl.value : "",
      };
    }

    function collectAdvancedPayload() {
      const kind = (byokProviderEl && byokProviderEl.value) || "cmsgw_relay";
      const lbl = ((document.getElementById("byok_label") || {}).value || "").trim() || kind;
      const modelVal = (document.getElementById("byok_default_model") || {}).value || "";
      const authMode = (document.getElementById("byok_auth_mode") || {}).value || "ed25519";
      const bearerEl = document.getElementById("byok_bearer_token");
      const baseUrlEl = document.getElementById("byok_base_url");
      return {
        provider_kind: kind,
        provider_id: kind,
        label: lbl,
        base_url: baseUrlEl ? baseUrlEl.value : "",
        default_model: modelVal,
        model: modelVal,
        api_key: "",
        client_id: (document.getElementById("byok_client_id") || {}).value || "",
        account_mode: (document.getElementById("byok_account_mode") || {}).value || "pinned",
        pinned_account_id: (document.getElementById("byok_pinned_account_id") || {}).value || "",
        auth_mode: authMode,
        ed25519_private_key_pem: (document.getElementById("byok_ed25519_pem") || {}).value || "",
        bearer_token: bearerEl ? bearerEl.value : "",
        gcp_project: (document.getElementById("byok_gcp_project") || {}).value || "",
        gcp_location: (document.getElementById("byok_gcp_location") || {}).value || "us-central1",
        sa_json: (document.getElementById("byok_sa_json") || {}).value || "",
      };
    }

    if (oauthForm) {
      oauthForm.addEventListener("submit", (ev) => {
        ev.preventDefault();
        return startGoogleOAuth({
          label: oauthLabelEl ? oauthLabelEl.value : "",
          slotId: "",
          btn: oauthConnectBtn,
        });
      });
    }

    if (geminiTestBtn) {
      geminiTestBtn.addEventListener("click", () =>
        runBusy(geminiTestBtn, "測試連線中…", () => runSlotTest({ ...collectGeminiPayload(), inline_only: true }))
      );
    }
    if (geminiForm) {
      geminiForm.addEventListener("submit", (ev) => {
        ev.preventDefault();
        return testAndSaveSlot(collectGeminiPayload(), geminiSaveBtn, () => {
          if (geminiKeyEl) geminiKeyEl.value = "";
          pendingCurlModels.gemini_ai_studio = "";
        });
      });
    }

    if (openaiTestBtn) {
      openaiTestBtn.addEventListener("click", () =>
        runBusy(openaiTestBtn, "測試連線中…", () => runSlotTest({ ...collectOpenAiPayload(), inline_only: true }))
      );
    }
    if (openaiForm) {
      openaiForm.addEventListener("submit", (ev) => {
        ev.preventDefault();
        return testAndSaveSlot(collectOpenAiPayload(), openaiSaveBtn, () => {
          if (openaiKeyEl) openaiKeyEl.value = "";
          pendingCurlModels.openai = "";
        });
      });
    }

    if (byokTestBtn) {
      byokTestBtn.addEventListener("click", () =>
        runBusy(byokTestBtn, "測試連線中…", () => runSlotTest({ ...collectAdvancedPayload(), inline_only: true }))
      );
    }
    if (byokForm) {
      byokForm.addEventListener("submit", (ev) => {
        ev.preventDefault();
        return testAndSaveSlot(collectAdvancedPayload(), byokSaveBtn, () => {
          const pemEl = document.getElementById("byok_ed25519_pem");
          const saEl = document.getElementById("byok_sa_json");
          const brEl = document.getElementById("byok_bearer_token");
          if (pemEl) pemEl.value = "";
          if (saEl) saEl.value = "";
          if (brEl) brEl.value = "";
        });
      });
    }

    function syncDeviceSlotSelectors(slots) {
      const llmSel = document.getElementById("llm_slot_id");
      const ttsSel = document.getElementById("tts_slot_id");
      const ttsCapable = new Set(["vertex_oauth", "cmsgw_relay", "gcp_vertex", "gemini_ai_studio"]);
      if (llmSel) {
        const prev = llmSel.value;
        llmSel.replaceChildren();
        llmSel.appendChild(new Option("關閉 AI 對話（僅使用免費本機功能）", "none"));
        for (const s of slots) {
          llmSel.appendChild(new Option(`${s.label} (${s.provider_kind} · ${s.key_masked})`, s.slot_id));
        }
        if ([...llmSel.options].some((o) => o.value === prev)) llmSel.value = prev;
      }
      if (ttsSel) {
        const prevT = ttsSel.value;
        ttsSel.replaceChildren();
        ttsSel.appendChild(new Option("不使用（改用免費本機語音）", "none"));
        for (const s of slots) {
          if (!ttsCapable.has(s.provider_kind)) continue;
          ttsSel.appendChild(new Option(`${s.label} (${s.provider_kind} · ${s.key_masked})`, s.slot_id));
        }
        if ([...ttsSel.options].some((o) => o.value === prevT)) ttsSel.value = prevT;
      }
    }

    function buildInlineEditForm(slot, hostCard) {
      const form = el("form", "cred-edit-form hidden");
      form.hidden = true;
      const defs = buildEditFieldDefs(slot);
      const controls = {};
      const grid = el("div", "grid-2");

      for (const def of defs) {
        const fid = `cred-edit-${slot.slot_id}-${def.key}`;
        const f = makeField(fid, def.label, def.tag, def.attrs);
        controls[def.key] = f;
        grid.appendChild(f.wrap);
      }
      form.appendChild(grid);

      const syncEditVisibility = () => {
        if (slot.provider_kind !== "cmsgw_relay") return;
        const acc = controls.account_mode ? controls.account_mode.inp.value : "pinned";
        const auth = controls.auth_mode ? controls.auth_mode.inp.value : "ed25519";
        if (controls.pinned_account_id) setVis(controls.pinned_account_id.wrap, acc === "pinned");
        if (controls.ed25519_private_key_pem) setVis(controls.ed25519_private_key_pem.wrap, auth === "ed25519");
        if (controls.bearer_token) setVis(controls.bearer_token.wrap, auth === "bearer");
      };
      if (controls.account_mode) controls.account_mode.inp.addEventListener("change", syncEditVisibility);
      if (controls.auth_mode) controls.auth_mode.inp.addEventListener("change", syncEditVisibility);
      syncEditVisibility();

      const editActions = el("div", "actions");
      const saveEditBtn = el("button", "btn btn-primary btn-sm", "儲存變更");
      saveEditBtn.type = "submit";
      const cancelEditBtn = el("button", "btn btn-sm", "取消");
      cancelEditBtn.type = "button";
      cancelEditBtn.addEventListener("click", () => setVis(form, false));

      editActions.appendChild(saveEditBtn);
      editActions.appendChild(cancelEditBtn);

      if (slot.provider_kind === "vertex_oauth") {
        const reauthBtn = el("button", "btn btn-sm", "重新授權 Google");
        reauthBtn.type = "button";
        reauthBtn.addEventListener("click", () => {
          startGoogleOAuth({
            label: controls.label ? controls.label.inp.value : slot.label,
            slotId: slot.slot_id,
            btn: reauthBtn,
          });
        });
        editActions.appendChild(reauthBtn);
      }

      form.appendChild(editActions);
      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const patch = {};
        let chosenProject = "";
        for (const def of defs) {
          const val = controls[def.key] ? controls[def.key].inp.value : "";
          if (def.projectSelect) {
            chosenProject = String(val || "").trim();
            continue;
          }
          if (def.secret) {
            if (String(val || "").trim()) patch[def.key] = val;
          } else {
            patch[def.key] = val;
          }
        }
        await runBusy(saveEditBtn, "儲存中…", async () => {
          try {
            const res = await apiJson(`/api/portal/credentials/slots/${encodeURIComponent(slot.slot_id)}`, {
              method: "PATCH",
              body: JSON.stringify(patch),
            });
            let updated = (res && res.slot) || slot;
            if (picker && chosenProject && chosenProject !== (slot.gcp_project || "")) {
              const pr = await picker.selectProject(slot, chosenProject);
              updated = (pr && pr.slot) || updated;
            }
            setBanner(byokStatus, `已更新槽位「${updated.label || patch.label || slot.label}」。`);
            await loadSlots();
          } catch (err) {
            setBanner(byokStatus, (err && err.message) || "更新憑證槽位失敗", true);
          }
        });
      });
      hostCard.appendChild(form);
      return form;
    }

    async function loadSlots() {
      try {
        const data = await apiJson("/api/portal/credentials/slots");
        const slots = data.slots || data.credentials || [];
        syncDeviceSlotSelectors(slots);
        byokList.replaceChildren();
        if (slots.length === 0) {
          byokList.appendChild(el("p", "muted", "目前尚未建立任何加密憑證槽位。"));
        } else {
          for (const s of slots) {
            const row = el("div", "cred-item");
            const head = el("div", "cred-item-head");
            const info = el("div", "cred-item-info");
            const titleText = s.label
              ? `${s.label} · ${s.provider_kind} (${s.key_masked})`
              : `${s.provider_kind} (${s.key_masked})`;
            info.appendChild(el("strong", null, titleText));
            const parts = [];
            if (s.provider_kind === "vertex_oauth" && s.google_email) parts.push(`帳號: ${s.google_email}`);
            if (s.provider_kind === "cmsgw_relay") {
              parts.push(`模式: ${s.account_mode || "pinned"}`);
              if (s.pinned_account_id) parts.push(`帳號: ${s.pinned_account_id}`);
            }
            if (s.base_url) parts.push(`URL: ${s.base_url}`);
            if (s.gcp_project) parts.push(`Project: ${s.gcp_project}`);
            if (s.gcp_location && (s.provider_kind === "vertex_oauth" || s.provider_kind === "gcp_vertex")) {
              parts.push(`區域: ${s.gcp_location}`);
            }
            if (s.default_model) parts.push(`預設模型: ${s.default_model}`);
            parts.push(`更新於 ${s.updated_at}`);
            info.appendChild(el("div", "muted", parts.join(" · ")));

            const actions = el("div", "actions cred-item-actions");
            const testBtn = el("button", "btn btn-sm", "測試");
            testBtn.type = "button";
            testBtn.addEventListener("click", () =>
              runBusy(testBtn, "測試中…", () => runSlotTest({ slot_id: s.slot_id, provider_id: s.provider_kind }))
            );

            const editBtn = el("button", "btn btn-sm cred-edit-btn", "編輯");
            editBtn.type = "button";

            const delBtn = el("button", "btn btn-danger btn-sm", "刪除");
            delBtn.type = "button";
            delBtn.addEventListener("click", async () => {
              const ok = await confirmModal("刪除憑證槽位", `確定要刪除「${s.label}」嗎？綁定該槽位的音箱將切回 Zero-AI / sherpa_local。`);
              if (!ok) return;
              try {
                await apiJson(`/api/portal/credentials/slots/${encodeURIComponent(s.slot_id)}`, { method: "DELETE" });
                setBanner(byokStatus, `已刪除槽位 ${s.label}。`);
                await loadSlots();
              } catch (err) {
                setBanner(byokStatus, err.message || "刪除槽位失敗", true);
              }
            });

            actions.appendChild(testBtn);
            actions.appendChild(editBtn);
            actions.appendChild(delBtn);
            head.appendChild(info);
            head.appendChild(actions);
            row.appendChild(head);

            const editForm = buildInlineEditForm(s, row);
            editBtn.addEventListener("click", () => {
              const willOpen = Boolean(editForm.hidden);
              setVis(editForm, willOpen);
              const projSel = document.getElementById(`cred-edit-${s.slot_id}-gcp_project`);
              if (willOpen && picker && s.provider_kind === "vertex_oauth" && projSel) {
                picker.fillSelect(projSel, s).catch((err) => setBanner(byokStatus, picker.errText(err, "載入專案清單失敗"), true));
              }
            });
            if (picker && s.provider_kind === "vertex_oauth" && !s.gcp_project) {
              row.appendChild(picker.buildPendingPicker(s, pickSlotId === s.slot_id && (pickMode === "pick" || pickMode === "error")));
            }
            if (autoSlotId && autoSlotId === s.slot_id && s.gcp_project) {
              setBanner(byokStatus, `已自動選定專案 ${s.gcp_project}`);
              autoSlotId = "";
            }

            byokList.appendChild(row);
          }
        }
        if (typeof onSlotsChanged === "function") await onSlotsChanged(slots);
        return slots;
      } catch (err) {
        setBanner(byokStatus, err.message || "載入憑證槽位失敗", true);
        return [];
      }
    }

    function applyParsedCurl(parsed) {
      if (!parsed || typeof parsed !== "object") return;
      if (parsed.providerId === "gemini_ai_studio") {
        switchVaultTab("gemini_ai_studio");
        if (geminiKeyEl && parsed.apiKey) geminiKeyEl.value = parsed.apiKey;
        pendingCurlModels.gemini_ai_studio = parsed.model || "";
        return;
      }
      if (parsed.providerId === "openai" || parsed.providerId === "openai_compat") {
        switchVaultTab("openai");
        if (openaiKeyEl && parsed.apiKey) openaiKeyEl.value = parsed.apiKey;
        if (openaiBaseUrlEl) {
          openaiBaseUrlEl.value = parsed.providerId === "openai" ? "" : (parsed.baseUrl || "");
        }
        pendingCurlModels.openai = parsed.model || "";
        return;
      }
      switchVaultTab("advanced");
      if (advDetails) advDetails.open = true;
      if (byokProviderEl) {
        byokProviderEl.value = parsed.providerId;
        syncAdvancedFieldVisibility();
      }
    }

    function checkOAuthReturnParams() {
      if (typeof window === "undefined" || !window.location) return;
      const params = new URLSearchParams(window.location.search || "");
      const oauthResult = params.get("oauth");
      if (!oauthResult) return;
      if (oauthResult === "ok") {
        const outcome = params.get("project") || "";
        pickSlotId = params.get("slot_id") || "";
        pickMode = outcome;
        if (outcome === "auto") autoSlotId = pickSlotId;
        setBanner(byokStatus, PROJECT_BANNERS[outcome] || "已完成 Google 帳號授權，Vertex AI 憑證槽位已建立並加密儲存。", outcome === "none" || outcome === "error");
      } else {
        const code = params.get("error_code") || "OAUTH_EXCHANGE_FAILED";
        const msg = OAUTH_ERR_MESSAGES[code] || `Google 授權失敗（${code}）。`;
        setBanner(byokStatus, msg, true);
      }
      if (window.history && typeof window.history.replaceState === "function") {
        params.delete("oauth");
        params.delete("slot_id");
        params.delete("project");
        params.delete("error_code");
        const cleanQs = params.toString();
        const nextUrl = cleanQs ? `${window.location.pathname}?${cleanQs}` : window.location.pathname;
        window.history.replaceState(null, "", nextUrl);
      }
    }

    async function checkOAuthConfigHint() {
      if (!oauthHintEl) return;
      try {
        const res = await apiJson("/api/portal/oauth/google/status");
        if (res && res.configured === false) {
          oauthHintEl.textContent = "此主機尚未設定 Google OAuth 用戶端，請改用其他分頁或聯繫管理員啟用。";
        }
      } catch {
        // Non-blocking status check; errors surface cleanly when user initiates OAuth.
      }
    }

    checkOAuthReturnParams();
    checkOAuthConfigHint();

    return { loadSlots, syncDeviceSlotSelectors, switchVaultTab, applyParsedCurl };
  };
})();
