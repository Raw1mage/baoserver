// Layer 3 Multi-Slot Encrypted Vault UI controller (pure DOM APIs, zero HTML sinks).
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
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
        } else {
          inp.setAttribute(k, v);
        }
      }
    }
    wrap.appendChild(lbl);
    wrap.appendChild(inp);
    return { wrap, inp };
  }

  globalThis.initCredentialsVault = function initCredentialsVault(deps) {
    const { apiJson, setBanner, confirmModal, withButtonBusy, onSlotsChanged } = deps;
    const runBusy = (btn, busyText, fn) => {
      if (typeof withButtonBusy === "function") return withButtonBusy(btn, busyText, fn);
      const commonBusy = globalThis.BaoPortalCommon && globalThis.BaoPortalCommon.withButtonBusy;
      return typeof commonBusy === "function" ? commonBusy(btn, busyText, fn) : fn();
    };
    const byokForm = document.getElementById("byok-form");
    const byokList = document.getElementById("byok-list");
    const byokStatus = document.getElementById("byok-status");
    const byokProviderEl = document.getElementById("byok_provider");
    const byokTestBtn = document.getElementById("byok-test-btn");
    const byokSaveBtn =
      document.getElementById("byok-save-btn") ||
      (byokForm && typeof byokForm.querySelector === "function" ? byokForm.querySelector('button[type="submit"]') : null);
    if (!byokForm || !byokList || !byokProviderEl) return null;

    // Inject multi-slot extended fields (cmsgw_relay + gcp_vertex) inside advanced <details> anchor
    const extraAnchor = document.getElementById("vault-extra-anchor");
    const advDetails = document.getElementById("vault-advanced-details");
    const extraContainer = el("div", "section-gap-sm");
    extraContainer.id = "vault-extra-fields";
    const fAccountMode = makeField("byok_account_mode", "cmsgw 帳號模式", "select", {
      options: [
        ["pinned", "pinned · 指定固定帳號"],
        ["gemini_cli_pool", "gemini_cli_pool · 共用帳號池 (Opt-in)"],
      ],
    });
    const fClientId = makeField("byok_client_id", "cmsgw Client ID", "input", {
      type: "text",
      placeholder: "baoserver",
    });
    const fPinnedAcc = makeField("byok_pinned_account_id", "Pinned Account ID（pinned 模式必填）", "input", {
      type: "text",
      placeholder: "gemini-cli-subscription-...",
    });
    const fAuthMode = makeField("byok_auth_mode", "cmsgw 認證方式", "select", {
      options: [
        ["ed25519", "Ed25519 私鑰 PEM（AES-GCM 內嵌加密儲存）"],
        ["bearer", "Bearer Token"],
      ],
    });
    const fPem = makeField("byok_ed25519_pem", "Ed25519 私鑰 PEM 內容", "textarea", {
      rows: "4",
      placeholder: "-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----",
    });
    const fSaJson = makeField("byok_sa_json", "GCP Service Account JSON", "textarea", {
      rows: "4",
      placeholder: '{"type":"service_account","project_id":...}',
    });
    const fProj = makeField("byok_gcp_project", "GCP Project ID", "input", {
      type: "text",
      placeholder: "my-gcp-project-id",
    });
    const fLoc = makeField("byok_gcp_location", "GCP Location", "input", {
      type: "text",
      value: "us-central1",
      placeholder: "us-central1",
    });

    const actionsDiv = byokForm.querySelector(".actions");
    extraContainer.appendChild(fClientId.wrap);
    extraContainer.appendChild(fAccountMode.wrap);
    extraContainer.appendChild(fPinnedAcc.wrap);
    extraContainer.appendChild(fAuthMode.wrap);
    extraContainer.appendChild(fPem.wrap);
    extraContainer.appendChild(fSaJson.wrap);
    extraContainer.appendChild(fProj.wrap);
    extraContainer.appendChild(fLoc.wrap);
    if (extraAnchor) {
      extraAnchor.appendChild(extraContainer);
    } else {
      byokForm.insertBefore(extraContainer, actionsDiv || null);
    }

    const apiKeyInput = document.getElementById("byok_api_key");
    const apiKeyField = apiKeyInput ? apiKeyInput.closest(".field") : null;
    const baseUrlInput = document.getElementById("byok_base_url");
    const baseUrlField = baseUrlInput ? baseUrlInput.closest(".field") : null;

    function syncVaultFieldVisibility() {
      const kind = byokProviderEl.value;
      const isRelay = kind === "cmsgw_relay";
      const isVertex = kind === "gcp_vertex";
      const isCompat = kind === "openai_compat";
      const isSimple = !isRelay && !isVertex;
      const useBearer = isRelay && fAuthMode.inp.value === "bearer";

      if (advDetails && (isRelay || isVertex || isCompat)) {
        advDetails.open = true;
      }
      if (apiKeyField) apiKeyField.style.display = isSimple || useBearer ? "" : "none";
      if (apiKeyInput) apiKeyInput.required = isSimple || useBearer;
      if (baseUrlField) baseUrlField.style.display = isVertex ? "none" : "";
      fClientId.wrap.style.display = isRelay ? "" : "none";
      fAccountMode.wrap.style.display = isRelay ? "" : "none";
      fPinnedAcc.wrap.style.display = isRelay && fAccountMode.inp.value === "pinned" ? "" : "none";
      fAuthMode.wrap.style.display = isRelay ? "" : "none";
      fPem.wrap.style.display = isRelay && !useBearer ? "" : "none";
      fSaJson.wrap.style.display = isVertex ? "" : "none";
      fProj.wrap.style.display = isRelay || isVertex ? "" : "none";
      fLoc.wrap.style.display = isRelay || isVertex ? "" : "none";
    }

    byokProviderEl.addEventListener("change", syncVaultFieldVisibility);
    fAuthMode.inp.addEventListener("change", syncVaultFieldVisibility);
    fAccountMode.inp.addEventListener("change", syncVaultFieldVisibility);
    syncVaultFieldVisibility();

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

    function syncDeviceSlotSelectors(slots) {
      const llmSel = document.getElementById("llm_slot_id");
      const ttsSel = document.getElementById("tts_slot_id");
      const ttsCapable = new Set(["cmsgw_relay", "gcp_vertex", "gemini_ai_studio"]);
      if (llmSel) {
        const prev = llmSel.value;
        llmSel.replaceChildren();
        llmSel.appendChild(new Option("關閉 AI 對話（僅使用免費本機功能）", "none"));
        for (const s of slots) {
          const text = `${s.label} (${s.provider_kind} · ${s.key_masked})`;
          llmSel.appendChild(new Option(text, s.slot_id));
        }
        if ([...llmSel.options].some((o) => o.value === prev)) llmSel.value = prev;
      }
      if (ttsSel) {
        const prevT = ttsSel.value;
        ttsSel.replaceChildren();
        ttsSel.appendChild(new Option("不使用（改用免費本機語音）", "none"));
        for (const s of slots) {
          if (!ttsCapable.has(s.provider_kind)) continue;
          const text = `${s.label} (${s.provider_kind} · ${s.key_masked})`;
          ttsSel.appendChild(new Option(text, s.slot_id));
        }
        if ([...ttsSel.options].some((o) => o.value === prevT)) ttsSel.value = prevT;
      }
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
            const info = el("div");
            const titleText = s.label
              ? `${s.label} · ${s.provider_kind} (${s.key_masked})`
              : `${s.provider_kind} (${s.key_masked})`;
            info.appendChild(el("strong", null, titleText));
            const parts = [];
            if (s.provider_kind === "cmsgw_relay") {
              parts.push(`模式: ${s.account_mode || "pinned"}`);
              if (s.pinned_account_id) parts.push(`帳號: ${s.pinned_account_id}`);
            }
            if (s.base_url) parts.push(`URL: ${s.base_url}`);
            if (s.gcp_project) parts.push(`Project: ${s.gcp_project}`);
            if (s.default_model) parts.push(`預設模型: ${s.default_model}`);
            parts.push(`更新於 ${s.updated_at}`);
            info.appendChild(el("div", "muted", parts.join(" · ")));

            const actions = el("div", "actions");
            const testBtn = el("button", "btn btn-sm", "測試");
            testBtn.type = "button";
            testBtn.addEventListener("click", () =>
              runBusy(testBtn, "測試中…", () => runSlotTest({ slot_id: s.slot_id, provider_id: s.provider_kind }))
            );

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
            actions.appendChild(delBtn);
            row.appendChild(info);
            row.appendChild(actions);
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

    function collectFormPayload() {
      const kind = byokProviderEl.value;
      const lbl = ((document.getElementById("byok_label") || {}).value || "").trim() || kind;
      const modelVal = (document.getElementById("byok_default_model") || {}).value || "";
      return {
        provider_kind: kind,
        provider_id: kind,
        label: lbl,
        base_url: baseUrlInput ? baseUrlInput.value : "",
        default_model: modelVal,
        model: modelVal,
        api_key: apiKeyInput ? apiKeyInput.value : "",
        client_id: fClientId.inp.value,
        account_mode: fAccountMode.inp.value,
        pinned_account_id: fPinnedAcc.inp.value,
        auth_mode: fAuthMode.inp.value,
        ed25519_private_key_pem: fPem.inp.value,
        bearer_token: apiKeyInput ? apiKeyInput.value : "",
        gcp_project: fProj.inp.value,
        gcp_location: fLoc.inp.value,
        sa_json: fSaJson.inp.value,
      };
    }

    if (byokTestBtn) {
      byokTestBtn.addEventListener("click", () =>
        runBusy(byokTestBtn, "測試連線中…", () =>
          runSlotTest({ ...collectFormPayload(), inline_only: true })
        )
      );
    }

    byokForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      setBanner(byokStatus, "");
      const payload = collectFormPayload();
      await runBusy(byokSaveBtn, "測試並儲存中…", async () => {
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
          if (apiKeyInput) apiKeyInput.value = "";
          fPem.inp.value = "";
          fSaJson.inp.value = "";
          const slot = res.slot || {};
          setBanner(byokStatus, `測試通過並已加密儲存「${slot.label || payload.label}」（${slot.key_masked || ""}）。`);
          await loadSlots();
        } catch (err) {
          setBanner(byokStatus, err.message || "連線測試通過，但建立槽位失敗", true);
        }
      });
    });

    return { loadSlots, syncDeviceSlotSelectors };
  };
})();
