/* Pure-DOM 1->2->3 MCP Agent Onboarding wizard, one-time reveal closure & management table (T4). */
(function () {
  const SCOPE_LABELS = {
    read: "讀取音箱狀態與播放紀錄",
    control: "音量、說話與播放控制",
    media: "管理播放清單與 YouTube 曲目",
    alarms: "設定與修改鬧鐘",
    voice_takeover: "接管音箱語音對話回合",
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function promptPasswordModal(title, message) {
    return new Promise((resolve) => {
      const backdrop = el("div", "modal-backdrop");
      const card = el("div", "modal-card");
      card.setAttribute("role", "dialog");
      card.setAttribute("aria-modal", "true");
      card.appendChild(el("h3", null, title));
      card.appendChild(el("p", "muted", message));
      const inp = Object.assign(el("input"), { type: "password", autocomplete: "current-password", placeholder: "輸入目前帳號密碼", required: true });
      const field = el("div", "field section-gap-sm");
      field.appendChild(inp);
      card.appendChild(field);
      const acts = el("div", "actions");
      const cancelBtn = Object.assign(el("button", "btn btn-sm", "取消"), { type: "button" });
      const okBtn = Object.assign(el("button", "btn btn-sm btn-primary", "確認驗證"), { type: "button" });
      acts.appendChild(cancelBtn);
      acts.appendChild(okBtn);
      card.appendChild(acts);
      backdrop.appendChild(card);
      document.body.appendChild(backdrop);

      const close = (val) => {
        if (typeof backdrop.remove === "function") backdrop.remove();
        resolve(val);
      };
      cancelBtn.addEventListener("click", () => close(null));
      okBtn.addEventListener("click", () => {
        const val = String(inp.value || "");
        if (val) close(val);
      });
      backdrop.addEventListener("click", (ev) => {
        if (ev && ev.target === backdrop) close(null);
      });
    });
  }

  async function copyText(text, btn, idleLabel, statusEl, setBanner) {
    let ok = false;
    if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(text);
        ok = true;
      } catch (_) {
        ok = false;
      }
    }
    if (ok && btn) {
      btn.textContent = "✓ 已複製";
      setTimeout(() => { btn.textContent = idleLabel; }, 2000);
    } else if (statusEl && setBanner) {
      setBanner(statusEl, "請手動選取文字框內容進行複製。");
    }
  }

  function initAgentsPage(deps) {
    const { apiJson, setBanner, confirmModal, withButtonBusy } = deps;
    const runBusy = typeof withButtonBusy === "function" ? withButtonBusy : async (_b, _l, fn) => fn();
    const statusEl = document.getElementById("agents-status");
    const wizardMount = document.getElementById("agents-wizard-mount");
    const revealMount = document.getElementById("agents-reveal-mount");
    const listMount = document.getElementById("agents-list-mount");
    const refreshBtn = document.getElementById("agents-refresh-btn");
    if (!wizardMount || !listMount) return;

    let state = {
      step: 1,
      reauthFresh: false,
      devices: [],
      allowedScopes: Object.keys(SCOPE_LABELS),
      agents: [],
      draftName: "",
      draftDevs: new Set(),
      draftLocked: true,
      draftScopes: new Set(Object.keys(SCOPE_LABELS)),
    };

    // Security guarantee: revealed token exists ONLY inside this memory closure and is wiped on close/pagehide.
    let activeReveal = null;

    function clearRevealMemory() {
      activeReveal = null;
      if (revealMount) {
        revealMount.replaceChildren();
        revealMount.hidden = true;
        revealMount.classList.add("hidden");
      }
    }

    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("pagehide", clearRevealMemory);
    }

    async function ensureReauthOrPrompt(reasonText) {
      if (state.reauthFresh) return true;
      const pw = await promptPasswordModal("身份確認（5 分鐘安全視窗）", reasonText || "請輸入目前帳號密碼以繼續敏感操作。");
      if (!pw) return false;
      try {
        const res = await apiJson("/api/portal/agents/reauth", { method: "POST", body: { password: pw } });
        state.reauthFresh = Boolean(res.reauth_fresh);
        return state.reauthFresh;
      } catch (err) {
        setBanner(statusEl, err.message || "密碼驗證失敗", true);
        return false;
      }
    }

    function renderReveal(bundle) {
      activeReveal = {
        promptText: String(bundle.prompt_text || ""),
        jsonText: String(bundle.mcp_config_json || JSON.stringify(bundle.mcp_config || {}, null, 2)),
        agentName: String((bundle.agent && bundle.agent.display_name) || ""),
        tab: "prompt",
      };
      if (!revealMount) return;
      revealMount.hidden = false;
      revealMount.className = "card token-reveal-box section-gap";
      revealMount.replaceChildren();

      const head = el("div", "card-head");
      head.appendChild(el("h2", null, `步驟 3｜複製連線提示詞（${activeReveal.agentName}）`));
      const closeBtn = Object.assign(el("button", "btn btn-sm btn-primary", "我已複製，關閉並清除憑證"), { id: "agent-reveal-close-btn", type: "button" });
      closeBtn.addEventListener("click", clearRevealMemory);
      head.appendChild(closeBtn);
      revealMount.appendChild(head);

      const warn = el("div", "status-banner warn", "一次性顯示：Bearer 權杖僅在本次畫面記憶保留，關閉或離開頁面後將立即清除且無法再次檢視。");
      revealMount.appendChild(warn);

      const tabBar = el("div", "reveal-tabs");
      const tabPrompt = Object.assign(el("button", "reveal-tab-btn active", "直接貼給 AI 助理"), { id: "agent-tab-prompt", type: "button" });
      const tabJson = Object.assign(el("button", "reveal-tab-btn", "進階 JSON 設定"), { id: "agent-tab-json", type: "button" });
      tabPrompt.setAttribute("aria-selected", "true");
      tabJson.setAttribute("aria-selected", "false");
      tabBar.appendChild(tabPrompt);
      tabBar.appendChild(tabJson);
      revealMount.appendChild(tabBar);

      const promptPane = el("div", "section-gap-sm");
      promptPane.id = "agent-pane-prompt";
      const promptPre = el("pre", "token-code-pre", activeReveal.promptText);
      promptPre.id = "agent-reveal-prompt";
      const copyPromptBtn = Object.assign(el("button", "btn btn-primary btn-sm", "📋 複製給 AI 助理的提示詞"), { id: "agent-copy-prompt-btn", type: "button" });
      copyPromptBtn.addEventListener("click", () => copyText(activeReveal ? activeReveal.promptText : "", copyPromptBtn, "📋 複製給 AI 助理的提示詞", statusEl, setBanner));
      promptPane.appendChild(promptPre);
      promptPane.appendChild(copyPromptBtn);

      const jsonPane = el("div", "section-gap-sm hidden");
      jsonPane.id = "agent-pane-json";
      jsonPane.hidden = true;
      const jsonPre = el("pre", "token-code-pre", activeReveal.jsonText);
      jsonPre.id = "agent-reveal-json";
      const copyJsonBtn = Object.assign(el("button", "btn btn-sm", "📋 複製 mcpServers JSON"), { id: "agent-copy-json-btn", type: "button" });
      copyJsonBtn.addEventListener("click", () => copyText(activeReveal ? activeReveal.jsonText : "", copyJsonBtn, "📋 複製 mcpServers JSON", statusEl, setBanner));
      jsonPane.appendChild(jsonPre);
      jsonPane.appendChild(copyJsonBtn);

      const switchTab = (key) => {
        const isPrompt = key === "prompt";
        tabPrompt.classList.toggle("active", isPrompt);
        tabJson.classList.toggle("active", !isPrompt);
        tabPrompt.setAttribute("aria-selected", String(isPrompt));
        tabJson.setAttribute("aria-selected", String(!isPrompt));
        promptPane.hidden = !isPrompt;
        promptPane.classList.toggle("hidden", !isPrompt);
        jsonPane.hidden = isPrompt;
        jsonPane.classList.toggle("hidden", isPrompt);
      };
      tabPrompt.addEventListener("click", () => switchTab("prompt"));
      tabJson.addEventListener("click", () => switchTab("json"));

      revealMount.appendChild(promptPane);
      revealMount.appendChild(jsonPane);
    }

    function renderWizard() {
      wizardMount.replaceChildren();
      const head = el("div", "card-head");
      head.appendChild(el("h2", null, "新增 AI 代理（1 → 2 → 3）"));
      const badge = el("span", state.reauthFresh ? "badge badge-ok" : "badge badge-off", state.reauthFresh ? "已通過安全驗證" : "步驟 1 需確認密碼");
      head.appendChild(badge);
      wizardMount.appendChild(head);

      const pills = el("div", "wizard-steps");
      for (const [num, label] of [[1, "1. 名稱與安全驗證"], [2, "2. 選擇音箱與權限"], [3, "3. 複製一次性連線提示"]]) {
        pills.appendChild(el("span", state.step === num ? "wizard-step active" : "wizard-step", label));
      }
      wizardMount.appendChild(pills);

      if (state.step === 1) {
        const nameField = el("div", "field");
        nameField.appendChild(el("label", null, "為這台 AI 助理取個容易辨識的名稱（1–40 字）"));
        const nameInp = Object.assign(el("input"), { id: "agent-display-name", type: "text", maxlength: 40, placeholder: "例如：我的 OpenCode、辦公室 Claude Code", value: state.draftName });
        nameInp.addEventListener("input", () => { state.draftName = nameInp.value; });
        nameField.appendChild(nameInp);
        wizardMount.appendChild(nameField);

        let pwInp = null;
        if (!state.reauthFresh) {
          const pwField = el("div", "field");
          pwField.appendChild(el("label", null, "安全確認：請輸入目前登入密碼（5 分鐘內免重覆輸入）"));
          pwInp = Object.assign(el("input"), { id: "agent-reauth-password", type: "password", autocomplete: "current-password", placeholder: "輸入目前帳號密碼" });
          pwField.appendChild(pwInp);
          wizardMount.appendChild(pwField);
        }

        const nextBtn = Object.assign(el("button", "btn btn-primary", "下一步：選擇音箱範圍 →"), { id: "agent-step1-next-btn", type: "button" });
        nextBtn.addEventListener("click", () => runBusy(nextBtn, "驗證中…", async () => {
          setBanner(statusEl, "");
          const cleanName = String(nameInp.value || "").trim();
          if (!cleanName || cleanName.length > 40) { setBanner(statusEl, "請輸入 1 到 40 字的代理名稱。", true); return; }
          state.draftName = cleanName;
          if (!state.reauthFresh) {
            const pw = pwInp ? String(pwInp.value || "") : "";
            if (!pw) { setBanner(statusEl, "請先輸入目前帳號密碼以完成步驟 1 驗證。", true); return; }
            try {
              await apiJson("/api/portal/agents/reauth", { method: "POST", body: { password: pw } });
              state.reauthFresh = true;
            } catch (err) {
              setBanner(statusEl, err.message || "密碼驗證失敗", true);
              return;
            }
          }
          if (!state.draftDevs.size && state.devices.length) {
            state.devices.forEach((d) => state.draftDevs.add(d.devid));
          }
          state.step = 2;
          renderWizard();
        }));
        wizardMount.appendChild(el("div", "actions")).appendChild(nextBtn);
        return;
      }

      // Step 2: Select devices & scopes
      const devField = el("div", "field");
      devField.appendChild(el("label", null, "授權可操控的音箱（預設嚴格鎖定所選裝置）"));
      if (!state.devices.length) {
        devField.appendChild(el("p", "muted", "此帳號尚未綁定任何音箱；您仍可先建立代理，之後再於下方列表補綁裝置。"));
      } else {
        const devGrid = el("div", "checkbox-grid");
        for (const d of state.devices) {
          const lbl = el("label");
          const cb = Object.assign(el("input"), { type: "checkbox", checked: state.draftDevs.has(d.devid) });
          cb.addEventListener("change", () => {
            if (cb.checked) state.draftDevs.add(d.devid);
            else state.draftDevs.delete(d.devid);
          });
          lbl.appendChild(cb);
          lbl.appendChild(document.createTextNode(` ${d.nickname ? `${d.nickname} (${d.devid})` : d.devid}`));
          devGrid.appendChild(lbl);
        }
        devField.appendChild(devGrid);
      }
      const lockRow = el("div", "checkbox-row");
      const lockCb = Object.assign(el("input"), { id: "agent-device-locked", type: "checkbox", checked: state.draftLocked });
      lockCb.addEventListener("change", () => { state.draftLocked = lockCb.checked; });
      lockRow.appendChild(lockCb);
      lockRow.appendChild(el("label", null, "鎖定僅允許操作上述勾選的裝置（建議保持開啟）"));
      wizardMount.appendChild(devField);
      wizardMount.appendChild(lockRow);

      const scopeField = el("div", "field");
      scopeField.appendChild(el("label", null, "開放給 AI 助理的功能權限"));
      const scGrid = el("div", "scope-grid");
      for (const sc of state.allowedScopes) {
        const lbl = el("label");
        const cb = Object.assign(el("input"), { type: "checkbox", checked: state.draftScopes.has(sc) });
        cb.addEventListener("change", () => {
          if (cb.checked) state.draftScopes.add(sc);
          else state.draftScopes.delete(sc);
        });
        lbl.appendChild(cb);
        lbl.appendChild(document.createTextNode(` ${SCOPE_LABELS[sc] || sc}`));
        scGrid.appendChild(lbl);
      }
      scopeField.appendChild(scGrid);
      wizardMount.appendChild(scopeField);

      const acts = el("div", "actions");
      const backBtn = Object.assign(el("button", "btn", "← 上一步"), { type: "button" });
      backBtn.addEventListener("click", () => { state.step = 1; renderWizard(); });
      const createBtn = Object.assign(el("button", "btn btn-primary", "建立代理並顯示一次性連線提示 →"), { id: "agent-create-submit-btn", type: "button" });
      createBtn.addEventListener("click", () => runBusy(createBtn, "建立中…", async () => {
        setBanner(statusEl, "");
        if (!state.draftScopes.size) { setBanner(statusEl, "請至少勾選一項功能權限。", true); return; }
        try {
          const res = await apiJson("/api/portal/agents", {
            method: "POST",
            body: {
              display_name: state.draftName,
              devids: Array.from(state.draftDevs),
              device_locked: state.draftLocked,
              scopes: Array.from(state.draftScopes),
            },
          });
          state.step = 1;
          state.draftName = "";
          renderReveal(res);
          setBanner(statusEl, `已建立「${res.agent.display_name}」的一次性連線權杖，請立即複製下方的提示詞。`);
          await loadAgents();
        } catch (err) {
          if (err && err.code === "PORTAL_REAUTH_REQUIRED") {
            state.reauthFresh = false;
            state.step = 1;
            renderWizard();
          }
          setBanner(statusEl, err.message || "建立 AI 代理失敗", true);
        }
      }));
      acts.appendChild(backBtn);
      acts.appendChild(createBtn);
      wizardMount.appendChild(acts);
    }

    function openScopeModal(agent) {
      const backdrop = el("div", "modal-backdrop");
      const card = el("div", "modal-card");
      card.appendChild(el("h3", null, `調整裝置與權限：${agent.display_name}`));
      const selectedDevs = new Set((agent.bindings || []).map((b) => b.devid));
      const selectedScopes = new Set(agent.scopes || state.allowedScopes);
      let locked = Boolean(agent.device_locked);

      const devWrap = el("div", "field");
      devWrap.appendChild(el("label", null, "授權音箱"));
      if (!state.devices.length) devWrap.appendChild(el("p", "muted", "目前無已配對裝置"));
      for (const d of state.devices) {
        const lbl = el("label", "checkbox-row");
        const cb = Object.assign(el("input"), { type: "checkbox", checked: selectedDevs.has(d.devid) });
        cb.addEventListener("change", () => { if (cb.checked) selectedDevs.add(d.devid); else selectedDevs.delete(d.devid); });
        lbl.appendChild(cb);
        lbl.appendChild(document.createTextNode(` ${d.nickname || d.devid}`));
        devWrap.appendChild(lbl);
      }
      card.appendChild(devWrap);

      const lockLbl = el("label", "checkbox-row");
      const lockCb = Object.assign(el("input"), { type: "checkbox", checked: locked });
      lockCb.addEventListener("change", () => { locked = lockCb.checked; });
      lockLbl.appendChild(lockCb);
      lockLbl.appendChild(document.createTextNode(" 僅限以上勾選裝置 (device_locked)"));
      card.appendChild(lockLbl);

      const scWrap = el("div", "field");
      scWrap.appendChild(el("label", null, "權限範圍"));
      for (const sc of state.allowedScopes) {
        const lbl = el("label", "checkbox-row");
        const cb = Object.assign(el("input"), { type: "checkbox", checked: selectedScopes.has(sc) });
        cb.addEventListener("change", () => { if (cb.checked) selectedScopes.add(sc); else selectedScopes.delete(sc); });
        lbl.appendChild(cb);
        lbl.appendChild(document.createTextNode(` ${SCOPE_LABELS[sc] || sc}`));
        scWrap.appendChild(lbl);
      }
      card.appendChild(scWrap);

      const acts = el("div", "actions");
      const cancelBtn = Object.assign(el("button", "btn btn-sm", "取消"), { type: "button" });
      const saveBtn = Object.assign(el("button", "btn btn-sm btn-primary", "儲存權限"), { type: "button" });
      cancelBtn.addEventListener("click", () => { if (typeof backdrop.remove === "function") backdrop.remove(); });
      saveBtn.addEventListener("click", () => runBusy(saveBtn, "儲存中…", async () => {
        if (!await ensureReauthOrPrompt("修改裝置權限需確認目前帳號密碼。")) return;
        try {
          await apiJson(`/api/portal/agents/${encodeURIComponent(agent.agent_id)}`, {
            method: "PATCH",
            body: { devids: Array.from(selectedDevs), device_locked: locked, scopes: Array.from(selectedScopes) },
          });
          if (typeof backdrop.remove === "function") backdrop.remove();
          setBanner(statusEl, `已更新「${agent.display_name}」的裝置授權範圍。`);
          await loadAgents();
        } catch (err) {
          setBanner(statusEl, err.message || "更新失敗", true);
        }
      }));
      acts.appendChild(cancelBtn);
      acts.appendChild(saveBtn);
      card.appendChild(acts);
      backdrop.appendChild(card);
      document.body.appendChild(backdrop);
    }

    function renderList() {
      listMount.replaceChildren();
      if (!state.agents.length) {
        listMount.appendChild(el("p", "muted", "尚未建立任何外部 AI 代理連線。使用上方 1→2→3 精靈即可開始。"));
        return;
      }
      const wrap = el("div", "excel-sheet-wrap");
      const tbl = el("table", "agents-table");
      const thead = el("thead");
      const hr = el("tr");
      for (const col of ["名稱", "狀態", "憑證", "裝置範圍", "語音接管", "建立時間", "操作"]) hr.appendChild(el("th", null, col));
      thead.appendChild(hr);
      tbl.appendChild(thead);

      const tbody = el("tbody");
      for (const ag of state.agents) {
        const tr = el("tr");
        tr.appendChild(el("td", null, ag.display_name));
        const stTd = el("td");
        stTd.appendChild(el("span", ag.status === "active" ? "badge badge-ok" : "badge badge-off", ag.status === "active" ? "啟用中" : "已停用"));
        tr.appendChild(stTd);
        const credTxt = ag.credential ? `${ag.credential.token_prefix}…` : "無有效權杖";
        tr.appendChild(el("td", null, credTxt));
        const devNames = (ag.bindings || []).map((b) => b.nickname || b.devid).join("、") || (ag.device_locked ? "未指定裝置（已鎖定）" : "帳號全部裝置");
        tr.appendChild(el("td", null, `${devNames}${ag.device_locked ? "" : "（不限裝置）"}`));
        const leaseTxt = (ag.voice_leases || []).length ? ag.voice_leases.map((l) => `${l.devid} (${l.status})`).join(", ") : "無作用中接管";
        tr.appendChild(el("td", null, leaseTxt));
        tr.appendChild(el("td", null, String(ag.created_at || "").slice(0, 16).replace("T", " ")));

        const actTd = el("td");
        const acts = el("div", "actions");
        const rotBtn = Object.assign(el("button", "btn btn-sm btn-primary", "輪替金鑰"), { type: "button" });
        rotBtn.addEventListener("click", () => runBusy(rotBtn, "輪替中…", async () => {
          if (!await ensureReauthOrPrompt("輪替金鑰會使舊權杖立即失效，請輸入密碼確認。")) return;
          try {
            const res = await apiJson(`/api/portal/agents/${encodeURIComponent(ag.agent_id)}/rotate`, { method: "POST", body: {} });
            renderReveal(res);
            setBanner(statusEl, `已為「${ag.display_name}」產生新權杖，舊權杖已失效。`);
            await loadAgents();
          } catch (err) {
            setBanner(statusEl, err.message || "輪替失敗", true);
          }
        }));

        const renBtn = Object.assign(el("button", "btn btn-sm", "更名"), { type: "button" });
        renBtn.addEventListener("click", async () => {
          const next = typeof window !== "undefined" && typeof window.prompt === "function" ? window.prompt("輸入新的代理名稱（1–40 字）：", ag.display_name) : "";
          if (!next || !next.trim() || next.trim() === ag.display_name) return;
          if (!await ensureReauthOrPrompt("重新命名代理需確認目前帳號密碼。")) return;
          try {
            await apiJson(`/api/portal/agents/${encodeURIComponent(ag.agent_id)}`, { method: "PATCH", body: { display_name: next.trim() } });
            setBanner(statusEl, "已更新代理名稱。");
            await loadAgents();
          } catch (err) {
            setBanner(statusEl, err.message || "更名失敗", true);
          }
        });

        const scopeBtn = Object.assign(el("button", "btn btn-sm", "裝置範圍"), { type: "button" });
        scopeBtn.addEventListener("click", () => openScopeModal(ag));

        const togLabel = ag.status === "active" ? "停用" : "啟用";
        const togBtn = Object.assign(el("button", "btn btn-sm", togLabel), { type: "button" });
        togBtn.addEventListener("click", () => runBusy(togBtn, "處理中…", async () => {
          if (!await ensureReauthOrPrompt(`${togLabel} AI 代理需確認目前帳號密碼。`)) return;
          try {
            await apiJson(`/api/portal/agents/${encodeURIComponent(ag.agent_id)}`, {
              method: "PATCH",
              body: { status: ag.status === "active" ? "disabled" : "active" },
            });
            setBanner(statusEl, `已${togLabel}「${ag.display_name}」。`);
            await loadAgents();
          } catch (err) {
            setBanner(statusEl, err.message || `${togLabel}失敗`, true);
          }
        }));

        const delBtn = Object.assign(el("button", "btn btn-sm btn-danger", "刪除"), { type: "button" });
        delBtn.addEventListener("click", async () => {
          if (!await confirmModal("刪除 AI 代理", `確定要刪除「${ag.display_name}」嗎？此操作會立即撤銷該代理的所有權杖與語音接管。`)) return;
          if (!await ensureReauthOrPrompt("刪除 AI 代理需確認目前帳號密碼。")) return;
          await runBusy(delBtn, "刪除中…", async () => {
            try {
              await apiJson(`/api/portal/agents/${encodeURIComponent(ag.agent_id)}`, { method: "DELETE", body: {} });
              clearRevealMemory();
              setBanner(statusEl, `已刪除「${ag.display_name}」並撤銷憑證。`);
              await loadAgents();
            } catch (err) {
              setBanner(statusEl, err.message || "刪除失敗", true);
            }
          });
        });

        for (const b of [rotBtn, renBtn, scopeBtn, togBtn, delBtn]) acts.appendChild(b);
        actTd.appendChild(acts);
        tr.appendChild(actTd);
        tbody.appendChild(tr);
      }
      tbl.appendChild(tbody);
      wrap.appendChild(tbl);
      listMount.appendChild(wrap);
    }

    async function loadAgents() {
      try {
        const res = await apiJson("/api/portal/agents");
        state.agents = Array.isArray(res.agents) ? res.agents : [];
        state.devices = Array.isArray(res.devices) ? res.devices : [];
        state.reauthFresh = Boolean(res.reauth_fresh);
        if (Array.isArray(res.allowed_scopes) && res.allowed_scopes.length) {
          state.allowedScopes = res.allowed_scopes;
        }
        renderWizard();
        renderList();
      } catch (err) {
        setBanner(statusEl, err.message || "載入 AI 代理清單失敗", true);
      }
    }

    if (refreshBtn) refreshBtn.addEventListener("click", () => runBusy(refreshBtn, "載入中…", loadAgents));
    loadAgents();
  }

  globalThis.initAgentsPage = initAgentsPage;
})();
