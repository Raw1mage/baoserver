/* Shared Portal DOM, CSRF, fetch, modal, auth, dashboard, and history helpers. */

function getCsrfToken() {
  const meta = document.querySelector('meta[name="csrf-token"]');
  return meta ? meta.getAttribute("content") || "" : "";
}

function readAssetManifest() {
  if (typeof document === "undefined" || typeof document.querySelector !== "function") return {};
  const meta = document.querySelector('meta[name="portal-asset-manifest"]');
  const raw = meta && typeof meta.getAttribute === "function" ? meta.getAttribute("content") : "";
  if (!raw) return {};
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function assetUrl(name) {
  const clean = String(name || "").replace(/^\/portal\/static\//, "").split("?")[0];
  const ver = readAssetManifest()[clean];
  return ver ? `/portal/static/${clean}?v=${encodeURIComponent(String(ver))}` : `/portal/static/${clean}`;
}

function emitToast(opts) {
  const t = globalThis.BaoPortalToast;
  if (t && typeof t.showToast === "function") return t.showToast(opts);
  return null;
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
  if (!isError && (!el.dataset || el.dataset.noToast !== "1")) {
    emitToast({ key: el.id ? `banner:${el.id}` : "", message: String(msg), kind: "ok", durationMs: 4000 });
  }
}

function isRawBodyPayload(body) {
  if (typeof body === "string") return true;
  if (typeof FormData !== "undefined" && body instanceof FormData) return true;
  if (typeof Blob !== "undefined" && body instanceof Blob) return true;
  if (typeof URLSearchParams !== "undefined" && body instanceof URLSearchParams) return true;
  return typeof ArrayBuffer !== "undefined" && (body instanceof ArrayBuffer || ArrayBuffer.isView(body));
}

async function withButtonBusy(btn, busyText, fn) {
  if (!btn) return fn();
  if (btn.disabled) return undefined;
  const isIconOnly = Boolean(
    btn.classList &&
    typeof btn.classList.contains === "function" &&
    (btn.classList.contains("btn-icon") || btn.classList.contains("btn-icon-only"))
  );
  const hasBusyText = !isIconOnly && busyText !== undefined && busyText !== null;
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

function showApiRecoveryBanner(kind, message, retryFn) {
  const isAuth = kind === "auth";
  emitToast({
    key: `api-guard:${isAuth ? "auth" : "gateway"}`,
    kind: "err",
    message: String(message || "連線異常"),
    durationMs: 8000,
    actionLabel: isAuth ? "重新登入" : "重試",
    actionHref: isAuth ? "/portal/login" : "",
    onAction: !isAuth ? (() => (typeof retryFn === "function" ? retryFn() : window.location && window.location.reload && window.location.reload())) : null,
  });
  if (typeof document === "undefined" || typeof document.createElement !== "function") return;
  const existing = typeof document.getElementById === "function" ? document.getElementById("portal-api-guard-banner") : null;
  if (existing && typeof existing.remove === "function") existing.remove();
  const host = (typeof document.querySelector === "function" && document.querySelector("main.container")) || document.body;
  if (!host) return;
  const box = Object.assign(document.createElement("div"), { id: "portal-api-guard-banner", className: "status-banner err" });
  box.setAttribute("role", "alert");
  box.appendChild(Object.assign(document.createElement("span"), { textContent: String(message || "連線異常") }));
  const acts = Object.assign(document.createElement("div"), { className: "actions" });
  if (kind === "auth") {
    acts.appendChild(Object.assign(document.createElement("a"), { className: "btn btn-sm btn-primary", href: "/portal/login", textContent: "重新登入" }));
  } else {
    const retryBtn = Object.assign(document.createElement("button"), { type: "button", className: "btn btn-sm btn-primary", textContent: "重試" });
    retryBtn.addEventListener("click", () => {
      if (typeof box.remove === "function") box.remove();
      if (typeof retryFn === "function") Promise.resolve(retryFn()).catch(() => {});
      else if (typeof window !== "undefined" && window.location && typeof window.location.reload === "function") window.location.reload();
    });
    acts.appendChild(retryBtn);
  }
  const closeBtn = Object.assign(document.createElement("button"), { type: "button", className: "btn btn-sm", textContent: "關閉" });
  closeBtn.addEventListener("click", () => { if (typeof box.remove === "function") box.remove(); });
  acts.appendChild(closeBtn);
  box.appendChild(acts);
  if (typeof host.prepend === "function") host.prepend(box);
  else if (typeof host.appendChild === "function") host.appendChild(box);
}

async function apiJson(url, options = {}) {
  const headers = { ...(options.headers || {}) };
  const method = (options.method || "GET").toUpperCase();
  const fetchOptions = { ...options, method, headers, credentials: "same-origin" };
  if (options.body !== undefined) {
    if (!isRawBodyPayload(options.body)) fetchOptions.body = JSON.stringify(options.body);
    if (method !== "GET" && method !== "HEAD" && typeof fetchOptions.body === "string") {
      headers["Content-Type"] = headers["Content-Type"] || "application/json";
    }
  }
  if (method !== "GET" && method !== "HEAD") headers["X-CSRF-Token"] = getCsrfToken();
  const resp = await fetch(url, fetchOptions);
  const ctypeRaw = resp && resp.headers && typeof resp.headers.get === "function"
    ? resp.headers.get("content-type") || ""
    : (resp && resp.headers && (resp.headers["content-type"] || resp.headers["Content-Type"])) || "";
  const ctype = String(ctypeRaw).toLowerCase();
  const isHtml = ctype.includes("text/html") || ctype.includes("application/xhtml");
  const respUrl = String((resp && resp.url) || "");
  const isLoginRedirect = Boolean(resp && resp.redirected && respUrl.includes("/portal/login"));
  const isAuthEndpoint = String(url || "").includes("/api/portal/auth/");
  const isGatewayStatus = Boolean(resp && (resp.status === 502 || resp.status === 503 || resp.status === 504));
  if (isLoginRedirect || isHtml || (ctype && !ctype.includes("json"))) {
    const rawText = typeof resp.text === "function" ? await resp.text().catch(() => "") : "";
    const looksLogin = isLoginRedirect || respUrl.includes("/portal/login") || /id=["']login-form["']/i.test(rawText);
    const code = looksLogin || (resp && resp.status === 401) ? "PORTAL_AUTH_EXPIRED" : "PORTAL_GATEWAY_HTML";
    const msg = code === "PORTAL_AUTH_EXPIRED"
      ? "登入工作階段已失效，請重新登入。"
      : `閘道或代理回應非 JSON（HTTP ${(resp && resp.status) || 502}），請重試。`;
    const err = Object.assign(new Error(msg), { status: (resp && resp.status) || (code === "PORTAL_AUTH_EXPIRED" ? 401 : 502), code });
    showApiRecoveryBanner(code === "PORTAL_AUTH_EXPIRED" ? "auth" : "gateway", msg, () => apiJson(url, options));
    throw err;
  }
  let payload = {};
  if (typeof resp.json === "function") {
    try { payload = await resp.json(); } catch { payload = {}; }
  }
  if (resp && resp.status === 401 && !isAuthEndpoint) {
    const msg = (payload && payload.error && payload.error.message) || "登入工作階段已失效，請重新登入。";
    const err = Object.assign(new Error(msg), { status: 401, code: "PORTAL_AUTH_EXPIRED" });
    showApiRecoveryBanner("auth", msg);
    throw err;
  }
  if (!resp || !resp.ok) {
    const st = (resp && resp.status) || 500;
    const isGw = isGatewayStatus && (!payload || !payload.error);
    const errMsg = (payload && payload.error && payload.error.message) || (isGw ? `閘道暫時無法連線（HTTP ${st}），請重試。` : `HTTP ${st}`);
    const code = (payload && payload.error && payload.error.code) || (isGw ? "PORTAL_GATEWAY_HTML" : "");
    const err = Object.assign(new Error(errMsg), { status: st, code });
    if (isGw) showApiRecoveryBanner("gateway", errMsg, () => apiJson(url, options));
    else if (st === 429) emitToast({ key: "portal-rate-limit", message: errMsg, kind: "warn", durationMs: 30000 });
    throw err;
  }
  return payload;
}

function confirmModal(title, message) {
  return new Promise((resolve) => {
    const backdrop = Object.assign(document.createElement("div"), { className: "modal-backdrop" });
    const card = Object.assign(document.createElement("div"), { className: "modal-card" });
    const actions = Object.assign(document.createElement("div"), { className: "actions" });
    const cancelBtn = Object.assign(document.createElement("button"), { type: "button", className: "btn", textContent: "取消" });
    const okBtn = Object.assign(document.createElement("button"), { type: "button", className: "btn btn-danger", textContent: "確認" });
    const finish = (result) => { backdrop.remove(); resolve(result); };
    cancelBtn.addEventListener("click", () => finish(false));
    okBtn.addEventListener("click", () => finish(true));
    actions.appendChild(cancelBtn); actions.appendChild(okBtn);
    card.appendChild(Object.assign(document.createElement("h3"), { textContent: title }));
    card.appendChild(Object.assign(document.createElement("p"), { textContent: message }));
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
  const form = document.getElementById("login-form"), statusEl = document.getElementById("login-status");
  if (!form) return;
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault(); setBanner(statusEl, "");
    try {
      await apiJson("/api/portal/auth/login", { method: "POST", body: JSON.stringify({ username: document.getElementById("username").value, password: document.getElementById("password").value }) });
      window.location.href = "/portal/";
    } catch (err) { setBanner(statusEl, err.message || "登入失敗", true); }
  });
}

function initRegisterPage() {
  const form = document.getElementById("register-form"), statusEl = document.getElementById("register-status");
  if (!form) return;
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault(); setBanner(statusEl, "");
    const password = document.getElementById("reg_password").value;
    if (password !== document.getElementById("reg_confirm").value) { setBanner(statusEl, "兩次輸入的密碼不一致。", true); return; }
    try {
      await apiJson("/api/portal/auth/register", { method: "POST", body: JSON.stringify({ invite_code: document.getElementById("invite_code").value, username: document.getElementById("reg_username").value, password }) });
      setBanner(statusEl, "註冊成功！請使用剛建立的帳號登入。"); form.reset();
    } catch (err) { setBanner(statusEl, err.message || "註冊失敗", true); }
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
        const row = Object.assign(document.createElement("div"), { className: "history-item" });
        const meta = Object.assign(document.createElement("div"), { className: "history-meta" });
        const delBtn = Object.assign(document.createElement("button"), { type: "button", className: "btn btn-sm", textContent: "刪除" });
        delBtn.addEventListener("click", async () => {
          if (!await confirmModal("刪除對話紀錄", "確定要刪除此筆對話紀錄嗎？此動作無法復原。")) return;
          try {
            await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/history/${encodeURIComponent(item.turn_id)}`, { method: "DELETE" });
            setBanner(statusEl, "已刪除指定對話紀錄。");
            await loadHistory();
          } catch (err) {
            setBanner(statusEl, err.message || "刪除失敗", true);
          }
        });
        meta.appendChild(Object.assign(document.createElement("span"), { textContent: String(item.created_at || "") }));
        meta.appendChild(delBtn);
        const techDetails = Object.assign(document.createElement("details"), { className: "history-tech-details" });
        techDetails.appendChild(Object.assign(document.createElement("summary"), { textContent: "技術資訊" }));
        techDetails.appendChild(Object.assign(document.createElement("span"), { className: "muted", textContent: `語音辨識 ${item.stt_ms}ms · AI 思考 ${item.llm_ms}ms · 總計 ${item.total_ms}ms` }));
        row.appendChild(meta);
        row.appendChild(Object.assign(document.createElement("div"), { className: "history-q", textContent: `問：${item.transcript}` }));
        row.appendChild(Object.assign(document.createElement("div"), { className: "history-a", textContent: `答：${item.reply_text}` }));
        row.appendChild(techDetails);
        listEl.appendChild(row);
      }
    } catch (err) {
      setBanner(statusEl, err.message || "載入對話紀錄失敗", true);
    }
  }

  selectEl.addEventListener("change", () => { offset = 0; loadHistory(); });
  if (searchForm) searchForm.addEventListener("submit", (ev) => { ev.preventDefault(); offset = 0; loadHistory(); });
  if (prevBtn) prevBtn.addEventListener("click", () => { offset = Math.max(0, offset - limit); loadHistory(); });
  if (nextBtn) nextBtn.addEventListener("click", () => { offset += limit; loadHistory(); });
  if (clearBtn) {
    clearBtn.addEventListener("click", async () => {
      const devid = selectEl.value;
      if (!devid || !await confirmModal("清除所有對話紀錄", `確定要清除裝置 ${devid} 的全部對話紀錄嗎？此動作無法復原。`)) return;
      try {
        await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/history`, { method: "DELETE" });
        offset = 0; setBanner(statusEl, "已清除該裝置的所有對話紀錄。"); await loadHistory();
      } catch (err) { setBanner(statusEl, err.message || "清除失敗", true); }
    });
  }
  if (selectEl.value) loadHistory();
}

globalThis.BaoPortalCommon = {
  getCsrfToken, assetUrl, setBanner, withButtonBusy, activateTabGroup, bindTabGroup,
  formatMqttError, apiJson, showApiRecoveryBanner, emitToast, confirmModal,
  bindLogout, initLoginPage, initRegisterPage, initHistoryPage,
};
