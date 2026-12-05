/* Shared Portal DOM, CSRF, fetch, modal, auth, dashboard, and history helpers. */

function getCsrfToken() {
  const meta = document.querySelector('meta[name="csrf-token"]');
  return meta ? meta.getAttribute("content") || "" : "";
}

function setBanner(el, msg, isError = false) {
  if (!el) return;
  if (!msg) {
    el.textContent = "";
    el.className = "status-banner hidden";
    return;
  }
  el.textContent = msg;
  el.className = isError ? "status-banner err" : "status-banner ok";
}

function isRawBodyPayload(body) {
  if (typeof body === "string") return true;
  if (typeof FormData !== "undefined" && body instanceof FormData) return true;
  if (typeof Blob !== "undefined" && body instanceof Blob) return true;
  if (typeof URLSearchParams !== "undefined" && body instanceof URLSearchParams) return true;
  if (typeof ArrayBuffer !== "undefined" && (body instanceof ArrayBuffer || ArrayBuffer.isView(body))) {
    return true;
  }
  return false;
}

async function withButtonBusy(btn, busyText, fn) {
  if (!btn) return fn();
  if (btn.disabled) return undefined;
  const hasBusyText = busyText !== undefined && busyText !== null;
  const origText = hasBusyText ? btn.textContent : "";
  btn.disabled = true;
  if (typeof btn.setAttribute === "function") {
    btn.setAttribute("aria-busy", "true");
  }
  if (hasBusyText) {
    btn.textContent = String(busyText);
  }
  try {
    return await fn();
  } finally {
    btn.disabled = false;
    if (typeof btn.removeAttribute === "function") {
      btn.removeAttribute("aria-busy");
    } else if (typeof btn.setAttribute === "function") {
      btn.setAttribute("aria-busy", "false");
    }
    if (hasBusyText) {
      btn.textContent = origText;
    }
  }
}

function activateTabGroup(tabButtons, targetKey, attrName, setVisibleFn) {
  tabButtons.forEach((btn) => {
    const active = btn.getAttribute(attrName) === targetKey;
    btn.setAttribute("aria-selected", active ? "true" : "false");
    btn.setAttribute("tabindex", active ? "0" : "-1");
    const panelId = btn.getAttribute("aria-controls");
    const panel = panelId ? document.getElementById(panelId) : null;
    if (typeof setVisibleFn === "function") {
      setVisibleFn(panel, active);
    } else if (panel) {
      panel.hidden = !active;
      if (active) panel.classList.remove("hidden");
      else panel.classList.add("hidden");
    }
  });
}

function bindTabGroup(tabButtons, attrName, setVisibleFn) {
  if (!tabButtons || !tabButtons.length) return;
  tabButtons.forEach((btn, idx) => {
    const selected = btn.getAttribute("aria-selected") === "true";
    btn.setAttribute("tabindex", selected ? "0" : "-1");
    btn.addEventListener("click", () => {
      activateTabGroup(tabButtons, btn.getAttribute(attrName), attrName, setVisibleFn);
    });
    btn.addEventListener("keydown", (ev) => {
      let nextIdx = -1;
      if (ev.key === "ArrowRight") nextIdx = (idx + 1) % tabButtons.length;
      else if (ev.key === "ArrowLeft") nextIdx = (idx - 1 + tabButtons.length) % tabButtons.length;
      else if (ev.key === "Home") nextIdx = 0;
      else if (ev.key === "End") nextIdx = tabButtons.length - 1;
      if (nextIdx >= 0) {
        ev.preventDefault();
        const targetBtn = tabButtons[nextIdx];
        activateTabGroup(tabButtons, targetBtn.getAttribute(attrName), attrName, setVisibleFn);
        if (typeof targetBtn.focus === "function") targetBtn.focus();
      }
    });
  });
}

const MQTT_ONBOARDING_GUIDANCE =
  "這台音箱尚未連上遠端發聲服務，無法從網頁直接遙控說話；您可以先對著音箱說「小豹小豹，今天幾點」測試基本功能，或前往「聲音與 AI → 遠端遙控音箱」確認連線。";

function formatMqttError(err, opts = {}) {
  const rawMsg = String((err && err.message) || "");
  const errCode = String((err && err.code) || "");
  const isUnsubscribed = /not subscribed|push topic/i.test(rawMsg);
  const isMqttOffline =
    (err && err.status === 409) ||
    errCode === "MQTT_DEVICE_OFFLINE" ||
    /mqtt|unreachable|downlink|broker|not active|offline|socket write|live :1883/i.test(rawMsg);

  if (opts.context === "onboarding") {
    if (isMqttOffline || !/[\u4e00-\u9fff]/.test(rawMsg)) {
      return MQTT_ONBOARDING_GUIDANCE;
    }
    return rawMsg;
  }
  if (isUnsubscribed) {
    return "音箱已連線但尚未完成遠端推播訂閱，暫時無法從網頁遙控。請稍候幾秒後點「重新檢查連線」，或確認音箱遠端控制通道已就緒。";
  }
  if (isMqttOffline) {
    return "音箱目前尚未連上遠端推播服務，暫時無法執行遙控指令。請確認音箱已開機並連網，或稍後點「重新檢查連線」再試。";
  }
  if (/tts broadcast text must be 1..200/i.test(rawMsg)) {
    return "請輸入 1 到 200 字的語音廣播內容後再試一次。";
  }
  if (/volume must be an integer/i.test(rawMsg)) {
    return "音量必須是 0 到 10 之間的整數。";
  }
  if (rawMsg && /[\u4e00-\u9fff]/.test(rawMsg)) {
    return rawMsg;
  }
  return opts.fallback || "無法傳送遠端控制指令至音箱，請確認音箱連線狀態後再試。";
}

async function apiJson(url, options = {}) {
  const headers = { ...(options.headers || {}) };
  const method = (options.method || "GET").toUpperCase();
  const fetchOptions = {
    ...options,
    method,
    headers,
    credentials: "same-origin",
  };
  if (options.body !== undefined) {
    if (!isRawBodyPayload(options.body)) {
      fetchOptions.body = JSON.stringify(options.body);
    }
    if (method !== "GET" && method !== "HEAD" && typeof fetchOptions.body === "string") {
      headers["Content-Type"] = headers["Content-Type"] || "application/json";
    }
  }
  if (method !== "GET" && method !== "HEAD") {
    headers["X-CSRF-Token"] = getCsrfToken();
  }
  const resp = await fetch(url, fetchOptions);
  let payload = {};
  try {
    payload = await resp.json();
  } catch {
    payload = {};
  }
  if (!resp.ok) {
    const errMsg = (payload && payload.error && payload.error.message) || `HTTP ${resp.status}`;
    const err = new Error(errMsg);
    err.status = resp.status;
    err.code = (payload && payload.error && payload.error.code) || "";
    throw err;
  }
  return payload;
}

function confirmModal(title, message) {
  return new Promise((resolve) => {
    const backdrop = document.createElement("div");
    backdrop.className = "modal-backdrop";

    const card = document.createElement("div");
    card.className = "modal-card";

    const h = document.createElement("h3");
    h.textContent = title;
    const p = document.createElement("p");
    p.textContent = message;

    const actions = document.createElement("div");
    actions.className = "actions";

    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "btn";
    cancelBtn.textContent = "取消";

    const okBtn = document.createElement("button");
    okBtn.type = "button";
    okBtn.className = "btn btn-danger";
    okBtn.textContent = "確認";

    function finish(result) {
      backdrop.remove();
      resolve(result);
    }

    cancelBtn.addEventListener("click", () => finish(false));
    okBtn.addEventListener("click", () => finish(true));
    actions.appendChild(cancelBtn);
    actions.appendChild(okBtn);
    card.appendChild(h);
    card.appendChild(p);
    card.appendChild(actions);
    backdrop.appendChild(card);
    document.body.appendChild(backdrop);
  });
}

function bindLogout() {
  const btn = document.getElementById("logout-btn");
  if (!btn) return;
  btn.addEventListener("click", async () => {
    try {
      await apiJson("/api/portal/auth/logout", { method: "POST", body: "{}" });
    } finally {
      window.location.href = "/portal/login";
    }
  });
}

function initLoginPage() {
  const form = document.getElementById("login-form");
  const statusEl = document.getElementById("login-status");
  if (!form) return;
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    setBanner(statusEl, "");
    const username = document.getElementById("username").value;
    const password = document.getElementById("password").value;
    try {
      await apiJson("/api/portal/auth/login", {
        method: "POST",
        body: JSON.stringify({ username, password }),
      });
      window.location.href = "/portal/";
    } catch (err) {
      setBanner(statusEl, err.message || "登入失敗", true);
    }
  });
}

function initRegisterPage() {
  const form = document.getElementById("register-form");
  const statusEl = document.getElementById("register-status");
  if (!form) return;
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    setBanner(statusEl, "");
    const inviteCode = document.getElementById("invite_code").value;
    const username = document.getElementById("reg_username").value;
    const password = document.getElementById("reg_password").value;
    const confirmPassword = document.getElementById("reg_confirm").value;
    if (password !== confirmPassword) {
      setBanner(statusEl, "兩次輸入的密碼不一致。", true);
      return;
    }
    try {
      await apiJson("/api/portal/auth/register", {
        method: "POST",
        body: JSON.stringify({
          invite_code: inviteCode,
          username,
          password,
        }),
      });
      setBanner(statusEl, "註冊成功！請使用剛建立的帳號登入。");
      form.reset();
    } catch (err) {
      setBanner(statusEl, err.message || "註冊失敗", true);
    }
  });
}

function initHistoryPage() {
  const selectEl = document.getElementById("history-device-select");
  const queryEl = document.getElementById("history-query");
  const searchForm = document.getElementById("history-search-form");
  const listEl = document.getElementById("history-list");
  const statusEl = document.getElementById("history-status");
  const clearBtn = document.getElementById("clear-history-btn");
  const prevBtn = document.getElementById("prev-page-btn");
  const nextBtn = document.getElementById("next-page-btn");
  const pageInfo = document.getElementById("page-info");
  if (!selectEl || !listEl) return;

  const limit = 20;
  let offset = 0;
  let total = 0;

  async function loadHistory() {
    const devid = selectEl.value;
    if (!devid) {
      listEl.replaceChildren();
      return;
    }
    const q = queryEl ? queryEl.value.trim() : "";
    const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (q) qs.set("q", q);
    try {
      const data = await apiJson(
        `/api/portal/devices/${encodeURIComponent(devid)}/history?${qs.toString()}`
      );
      total = Number(data.total || 0);
      const items = data.items || [];
      listEl.replaceChildren();

      if (pageInfo) {
        const curPage = Math.floor(offset / limit) + 1;
        const maxPage = Math.max(1, Math.ceil(total / limit));
        pageInfo.textContent = `第 ${curPage} / ${maxPage} 頁（共 ${total} 筆）`;
      }
      if (prevBtn) prevBtn.disabled = offset <= 0;
      if (nextBtn) nextBtn.disabled = offset + limit >= total;

      if (items.length === 0) {
        const empty = document.createElement("div");
        empty.className = "card";
        empty.textContent = "目前沒有符合條件的對話紀錄。";
        listEl.appendChild(empty);
        return;
      }

      for (const item of items) {
        const row = document.createElement("div");
        row.className = "history-item";

        const meta = document.createElement("div");
        meta.className = "history-meta";
        const ts = document.createElement("span");
        ts.textContent = String(item.created_at || "");

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "btn btn-sm";
        delBtn.textContent = "刪除";
        delBtn.addEventListener("click", async () => {
          const confirmed = await confirmModal("刪除對話紀錄", "確定要刪除此筆對話紀錄嗎？此動作無法復原。");
          if (!confirmed) return;
          try {
            await apiJson(
              `/api/portal/devices/${encodeURIComponent(devid)}/history/${encodeURIComponent(item.turn_id)}`,
              { method: "DELETE" }
            );
            setBanner(statusEl, "已刪除指定對話紀錄。");
            await loadHistory();
          } catch (err) {
            setBanner(statusEl, err.message || "刪除失敗", true);
          }
        });

        meta.appendChild(ts);
        meta.appendChild(delBtn);

        const qDiv = document.createElement("div");
        qDiv.className = "history-q";
        qDiv.textContent = `問：${item.transcript}`;

        const aDiv = document.createElement("div");
        aDiv.className = "history-a";
        aDiv.textContent = `答：${item.reply_text}`;

        const techDetails = document.createElement("details");
        techDetails.className = "history-tech-details";
        const techSum = document.createElement("summary");
        techSum.textContent = "技術資訊";
        const techInfo = document.createElement("span");
        techInfo.className = "muted";
        techInfo.textContent = `語音辨識 ${item.stt_ms}ms · AI 思考 ${item.llm_ms}ms · 總計 ${item.total_ms}ms`;
        techDetails.appendChild(techSum);
        techDetails.appendChild(techInfo);

        row.appendChild(meta);
        row.appendChild(qDiv);
        row.appendChild(aDiv);
        row.appendChild(techDetails);
        listEl.appendChild(row);
      }
    } catch (err) {
      setBanner(statusEl, err.message || "載入對話紀錄失敗", true);
    }
  }

  selectEl.addEventListener("change", () => {
    offset = 0;
    loadHistory();
  });
  if (searchForm) {
    searchForm.addEventListener("submit", (ev) => {
      ev.preventDefault();
      offset = 0;
      loadHistory();
    });
  }
  if (prevBtn) {
    prevBtn.addEventListener("click", () => {
      offset = Math.max(0, offset - limit);
      loadHistory();
    });
  }
  if (nextBtn) {
    nextBtn.addEventListener("click", () => {
      offset += limit;
      loadHistory();
    });
  }
  if (clearBtn) {
    clearBtn.addEventListener("click", async () => {
      const devid = selectEl.value;
      if (!devid) return;
      const confirmed = await confirmModal(
        "清除所有對話紀錄",
        `確定要清除裝置 ${devid} 的全部對話紀錄嗎？此動作無法復原。`
      );
      if (!confirmed) return;
      try {
        await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/history`, {
          method: "DELETE",
        });
        offset = 0;
        setBanner(statusEl, "已清除該裝置的所有對話紀錄。");
        await loadHistory();
      } catch (err) {
        setBanner(statusEl, err.message || "清除失敗", true);
      }
    });
  }

  if (selectEl.value) {
    loadHistory();
  }
}

globalThis.BaoPortalCommon = {
  getCsrfToken,
  setBanner,
  withButtonBusy,
  activateTabGroup,
  bindTabGroup,
  formatMqttError,
  apiJson,
  confirmModal,
  bindLogout,
  initLoginPage,
  initRegisterPage,
  initHistoryPage,
};
