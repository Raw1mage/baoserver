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
  const origText = btn.textContent;
  btn.disabled = true;
  if (typeof btn.setAttribute === "function") {
    btn.setAttribute("aria-busy", "true");
  }
  if (busyText !== undefined && busyText !== null) {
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
    btn.textContent = origText;
  }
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

function formatTransferUntil(rawIso) {
  let expLabel = rawIso || "10 分鐘內";
  if (!rawIso) return expLabel;
  try {
    const dt = new Date(rawIso);
    if (!Number.isNaN(dt.getTime())) {
      expLabel = dt.toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
    }
  } catch (_) {
    /* keep ISO fallback */
  }
  return expLabel;
}

function buildCopyCodeButton(code, statusTarget) {
  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "btn btn-sm";
  copyBtn.textContent = "複製配對碼";
  copyBtn.addEventListener("click", async () => {
    let copied = false;
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(code);
        copied = true;
      } catch (_) {
        copied = false;
      }
    }
    if (copied) {
      copyBtn.textContent = "已複製";
      setTimeout(() => {
        copyBtn.textContent = "複製配對碼";
      }, 2000);
    } else if (statusTarget) {
      setBanner(statusTarget, `請手動複製 6 位數配對碼：${code}`);
    }
  });
  return copyBtn;
}

function renderTransferBannerContent(container, prefixText, code, suffixText, statusTarget) {
  const codeEl = document.createElement("code");
  codeEl.className = "transfer-code-value";
  codeEl.textContent = code;
  const copyBtn = buildCopyCodeButton(code, statusTarget);
  container.replaceChildren(
    document.createTextNode(prefixText),
    codeEl,
    document.createTextNode(" "),
    copyBtn,
    document.createTextNode(suffixText)
  );
}

function initDashboardPage() {
  const listEl = document.getElementById("device-grid");
  const statusEl = document.getElementById("dashboard-status");
  const pairForm = document.getElementById("pair-form");
  const pairStatus = document.getElementById("pair-status");
  const pairInput = document.getElementById("pair_code");
  const inviteBtn = document.getElementById("create-invite-btn");
  const inviteStatus = document.getElementById("invite-status");
  const inviteCreated = document.getElementById("invite-created-box");
  const inviteList = document.getElementById("invite-list");
  if (!listEl) return;

  const activeTransferCodes = new Map();

  async function loadDevices() {
    try {
      const data = await apiJson("/api/portal/devices");
      const devices = data.devices || [];
      listEl.replaceChildren();
      if (devices.length === 0) {
        activeTransferCodes.clear();
        const empty = document.createElement("div");
        empty.className = "card";
        empty.textContent = "尚無已綁定音箱，請對音箱說「配對」並在上方輸入 6 位數配對碼。";
        listEl.appendChild(empty);
        return;
      }
      for (const dev of devices) {
        if (!dev.transfer_active) {
          activeTransferCodes.delete(dev.devid);
        }
        const card = document.createElement("div");
        card.className = "card";

        const head = document.createElement("div");
        head.className = "card-head";
        const title = document.createElement("strong");
        title.textContent = dev.nickname ? `${dev.nickname} (${dev.devid})` : dev.devid;
        const badge = document.createElement("span");
        badge.className = dev.online ? "badge badge-ok" : "badge badge-off";
        badge.textContent = dev.online ? "在線" : "離線";
        head.appendChild(title);
        head.appendChild(badge);

        const dl = document.createElement("dl");
        dl.className = "meta-list";
        const pairs = [
          ["裝置 ID", dev.devid],
          ["最後互動", dev.last_turn_at || "尚無"],
          ["累計對話", String(dev.total_turns ?? 0)],
          ["錯誤次數", String(dev.error_count ?? 0)],
          ["延遲 P50 / P95", `${dev.p50_ms ?? 0} ms / ${dev.p95_ms ?? 0} ms`],
        ];
        for (const [k, v] of pairs) {
          const dt = document.createElement("dt");
          dt.textContent = k;
          const dd = document.createElement("dd");
          dd.textContent = v;
          dl.appendChild(dt);
          dl.appendChild(dd);
        }

        const actions = document.createElement("div");
        actions.className = "actions";
        const setLink = document.createElement("a");
        setLink.className = "btn btn-primary btn-sm";
        setLink.href = `/portal/settings?devid=${encodeURIComponent(dev.devid)}`;
        setLink.textContent = "系統設定";
        const histLink = document.createElement("a");
        histLink.className = "btn btn-sm";
        histLink.href = `/portal/history?devid=${encodeURIComponent(dev.devid)}`;
        histLink.textContent = "對話紀錄";
        const transferBtn = document.createElement("button");
        transferBtn.type = "button";
        transferBtn.className = "btn btn-sm";
        transferBtn.textContent = "開放原地重新配對（10 分鐘）";
        transferBtn.addEventListener("click", async () => {
          try {
            const res = await apiJson(
              `/api/portal/devices/${encodeURIComponent(dev.devid)}/transfer-window`,
              {
                method: "POST",
                body: JSON.stringify({ ttl_s: 600 }),
              }
            );
            const transferCode = String(res.transfer_code || "");
            const expLabel = formatTransferUntil(res.transfer_allowed_until);
            if (transferCode) {
              activeTransferCodes.set(dev.devid, {
                code: transferCode,
                until: res.transfer_allowed_until || "",
                ttlS: res.transfer_code_ttl_s || 600,
              });
              if (pairStatus) {
                pairStatus.className = "status-banner ok";
                renderTransferBannerContent(
                  pairStatus,
                  `裝置 ${dev.devid} 原地移轉配對碼：`,
                  transferCode,
                  `（有效至 ${expLabel}），請於目標帳號的「6 位數配對碼」輸入完成移轉；期間對音箱說「進行配對」仍可使用。`,
                  statusEl
                );
              }
              setBanner(
                statusEl,
                `已開放裝置 ${dev.devid} 原地移轉視窗（配對碼 ${transferCode}，有效至 ${expLabel}）；期間對音箱說「進行配對」仍可使用。`
              );
            } else {
              setBanner(
                statusEl,
                `已開放裝置 ${dev.devid} 原地移轉視窗（有效至 ${expLabel}），請對小豹喊「進行配對」。`
              );
            }
            await loadDevices();
          } catch (err) {
            setBanner(statusEl, err.message || "開放原地移轉失敗", true);
          }
        });
        const unbindBtn = document.createElement("button");
        unbindBtn.type = "button";
        unbindBtn.className = "btn btn-danger btn-sm";
        unbindBtn.textContent = "解除綁定";
        unbindBtn.addEventListener("click", async () => {
          const ok = await confirmModal(
            "解除綁定音箱",
            `確定要解除綁定裝置 ${dev.devid} 嗎？解除後可重新透過語音配對綁定至其他帳號。`
          );
          if (!ok) return;
          try {
            await apiJson(`/api/portal/devices/${encodeURIComponent(dev.devid)}/unbind`, {
              method: "POST",
              body: "{}",
            });
            activeTransferCodes.delete(dev.devid);
            setBanner(statusEl, `已解除綁定裝置 ${dev.devid}。`);
            await loadDevices();
          } catch (err) {
            setBanner(statusEl, err.message || "解除綁定失敗", true);
          }
        });
        actions.appendChild(setLink);
        actions.appendChild(histLink);
        actions.appendChild(transferBtn);
        actions.appendChild(unbindBtn);

        card.appendChild(head);
        card.appendChild(dl);
        if (dev.transfer_active) {
          const banner = document.createElement("div");
          banner.className = "transfer-banner";
          const expLabel = formatTransferUntil(dev.transfer_allowed_until);
          const msg = document.createElement("span");
          const cachedTransfer = activeTransferCodes.get(dev.devid);
          if (cachedTransfer && cachedTransfer.code) {
            renderTransferBannerContent(
              msg,
              "原地移轉配對碼：",
              cachedTransfer.code,
              `（有效至 ${expLabel}），可直接於目標帳號輸入「6 位數配對碼」；期間對小豹喊「進行配對」仍可使用，成功前原綁定不中斷。`,
              statusEl
            );
          } else {
            msg.textContent = `原地移轉視窗開放中（有效至 ${expLabel}），可再次點擊上方按鈕取得 6 位數移轉碼，或對小豹喊「進行配對」，成功前原綁定不中斷。`;
          }
          const cancelBtn = document.createElement("button");
          cancelBtn.type = "button";
          cancelBtn.className = "btn btn-warn btn-sm";
          cancelBtn.textContent = "取消移轉";
          cancelBtn.addEventListener("click", async () => {
            try {
              await apiJson(
                `/api/portal/devices/${encodeURIComponent(dev.devid)}/transfer-window`,
                {
                  method: "DELETE",
                }
              );
              activeTransferCodes.delete(dev.devid);
              setBanner(pairStatus, "");
              setBanner(statusEl, `已取消裝置 ${dev.devid} 的原地移轉視窗。`);
              await loadDevices();
            } catch (err) {
              setBanner(statusEl, err.message || "取消移轉失敗", true);
            }
          });
          banner.appendChild(msg);
          banner.appendChild(cancelBtn);
          card.appendChild(banner);
        }
        card.appendChild(actions);
        listEl.appendChild(card);
      }
    } catch (err) {
      setBanner(statusEl, err.message || "載入裝置清單失敗", true);
    }
  }

  async function loadInvites() {
    if (!inviteList) return;
    try {
      const data = await apiJson("/api/portal/admin/invites");
      const items = data.invites || [];
      inviteList.replaceChildren();
      if (items.length === 0) {
        const p = document.createElement("p");
        p.className = "muted";
        p.textContent = "尚未產生任何邀請碼。";
        inviteList.appendChild(p);
        return;
      }
      for (const inv of items) {
        const row = document.createElement("div");
        row.className = "cred-item";
        const main = document.createElement("div");
        main.textContent = `${inv.invite_id.slice(0, 8)} · 狀態: ${inv.status} · 到期: ${inv.expires_at}`;
        const sub = document.createElement("div");
        sub.className = "muted";
        sub.textContent = inv.used_by_username
          ? `已由 ${inv.used_by_username} 於 ${inv.used_at} 使用`
          : `建立於 ${inv.created_at}`;
        row.appendChild(main);
        row.appendChild(sub);
        inviteList.appendChild(row);
      }
    } catch (err) {
      setBanner(inviteStatus, err.message || "載入邀請碼清單失敗", true);
    }
  }

  if (pairForm && pairInput) {
    pairForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      setBanner(pairStatus, "");
      try {
        const res = await apiJson("/api/portal/devices/pair", {
          method: "POST",
          body: JSON.stringify({ code: pairInput.value }),
        });
        pairInput.value = "";
        const devid = (res.device && res.device.devid) || "";
        if (devid) activeTransferCodes.delete(devid);
        setBanner(pairStatus, `綁定成功！裝置 ${devid} 已加入您的帳號。`);
        await loadDevices();
      } catch (err) {
        setBanner(pairStatus, err.message || "配對綁定失敗", true);
      }
    });
  }

  if (inviteBtn) {
    inviteBtn.addEventListener("click", async () => {
      setBanner(inviteStatus, "");
      try {
        const res = await apiJson("/api/portal/admin/invites", {
          method: "POST",
          body: "{}",
        });
        const inv = res.invite || {};
        if (inviteCreated) {
          inviteCreated.className = "invite-code-box";
          inviteCreated.textContent = `單次邀請碼：${inv.code || ""}（有效至 ${inv.expires_at || ""}，請妥善複製轉交）`;
        }
        await loadInvites();
      } catch (err) {
        setBanner(inviteStatus, err.message || "產生邀請碼失敗", true);
      }
    });
    loadInvites();
  }

  loadDevices();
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
        ts.textContent = `${item.created_at} · STT ${item.stt_ms}ms · LLM ${item.llm_ms}ms · 總計 ${item.total_ms}ms`;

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

        row.appendChild(meta);
        row.appendChild(qDiv);
        row.appendChild(aDiv);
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
  apiJson,
  confirmModal,
  bindLogout,
  initLoginPage,
  initRegisterPage,
  initDashboardPage,
  initHistoryPage,
};
