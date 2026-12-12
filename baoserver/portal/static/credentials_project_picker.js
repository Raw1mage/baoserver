// Post-consent GCP project picker for vertex_oauth slots (DD-11). DOM via createElement/textContent only.
(function () {
  const PROJECT_ERR = {
    OAUTH_PROJECT_API_DISABLED: "管理員尚未啟用 Cloud Resource Manager API，暫時無法列出專案。",
    OAUTH_PROJECT_LIST_FAILED: "無法取得 Google 專案清單，請稍後重試。",
    OAUTH_TOKEN_REVOKED: "Google 授權已失效，請先重新授權。",
    OAUTH_PROJECT_NOT_ACCESSIBLE: "所選專案不在此 Google 帳號可用清單中，請重新選擇。",
  };
  const slotUrl = (slotId, tail) => `/api/portal/oauth/google/slots/${encodeURIComponent(slotId)}/${tail}`;

  function mk(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  globalThis.createProjectPicker = function createProjectPicker(deps) {
    const { apiJson, setBanner, statusEl, onSelected } = deps;
    const errText = (err, fallback) => (err && PROJECT_ERR[err.code]) || (err && err.message) || fallback;

    async function fillSelect(sel, slot) {
      const res = await apiJson(slotUrl(slot.slot_id, "projects"));
      const rows = (res && res.projects) || [];
      const current = (res && res.current_project) || slot.gcp_project || "";
      sel.replaceChildren();
      if (!current) sel.appendChild(new Option("請選擇專案…", ""));
      for (const p of rows) {
        const name = p.display_name ? `${p.display_name} (${p.project_id})` : p.project_id;
        sel.appendChild(new Option(name, p.project_id));
      }
      if (current && !rows.some((p) => p.project_id === current)) sel.appendChild(new Option(current, current));
      sel.value = current;
      return rows.length;
    }

    async function selectProject(slot, projectId) {
      const res = await apiJson(slotUrl(slot.slot_id, "project"), { method: "POST", body: JSON.stringify({ project_id: projectId }) });
      setBanner(statusEl, `已選定專案 ${projectId}。`);
      if (typeof onSelected === "function") await onSelected((res && res.slot) || slot);
      return res;
    }

    function buildPendingPicker(slot, autoOpen, retryLabel) {
      const box = mk("div", "cred-project-picker");
      box.appendChild(mk("span", "badge cred-project-badge", "待選專案"));
      const sel = mk("select", "cred-project-select");
      sel.id = `cred-project-${slot.slot_id}`;
      sel.setAttribute("aria-label", "選擇 GCP 專案");
      const loadBtn = mk("button", "btn btn-sm", retryLabel ? "重試" : "載入專案");
      loadBtn.type = "button";
      const okBtn = mk("button", "btn btn-primary btn-sm", "確認");
      okBtn.type = "button";
      okBtn.disabled = true;
      const load = async () => {
        try {
          const n = await fillSelect(sel, slot);
          loadBtn.textContent = "重試";
          okBtn.disabled = n === 0;
          if (n === 0) setBanner(statusEl, "這個 Google 帳號下沒有可用的 GCP 專案，請先在 Google Cloud 建立專案後再重新整理。", true);
        } catch (err) {
          loadBtn.textContent = "重試";
          setBanner(statusEl, errText(err, "載入專案清單失敗"), true);
        }
      };
      loadBtn.addEventListener("click", load);
      okBtn.addEventListener("click", async () => {
        if (!sel.value) return;
        try {
          await selectProject(slot, sel.value);
        } catch (err) {
          setBanner(statusEl, errText(err, "選定專案失敗"), true);
        }
      });
      box.appendChild(sel);
      box.appendChild(okBtn);
      box.appendChild(loadBtn);
      if (autoOpen) load();
      return box;
    }

    return { fillSelect, selectProject, buildPendingPicker, errText };
  };
})();
