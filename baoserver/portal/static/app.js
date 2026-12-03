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

async function apiJson(url, options = {}) {
  const headers = { ...(options.headers || {}) };
  const method = (options.method || "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD") {
    headers["X-CSRF-Token"] = getCsrfToken();
    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
  }
  const resp = await fetch(url, {
    ...options,
    method,
    headers,
    credentials: "same-origin",
  });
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

  async function loadDevices() {
    try {
      const data = await apiJson("/api/portal/devices");
      const devices = data.devices || [];
      listEl.replaceChildren();
      if (devices.length === 0) {
        const empty = document.createElement("div");
        empty.className = "card";
        empty.textContent = "尚無已綁定音箱，請對音箱說「配對」並在上方輸入 6 位數配對碼。";
        listEl.appendChild(empty);
        return;
      }
      for (const dev of devices) {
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
            setBanner(
              statusEl,
              `已開放裝置 ${dev.devid} 原地移轉視窗（有效至 ${res.transfer_allowed_until || "10 分鐘內"}），請對小豹喊「進行配對」。`
            );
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
          let expLabel = dev.transfer_allowed_until || "";
          try {
            const dt = new Date(expLabel);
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
          const msg = document.createElement("span");
          msg.textContent = `原地移轉視窗開放中（有效至 ${expLabel}），請對小豹喊「進行配對」，再由新帳號輸入 6 位數；成功前原綁定不中斷。`;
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
  let lastPreviewObjectUrl = "";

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
    if (source === "host_cmsgw") {
      badgeEl.className = "badge badge-ok";
      badgeEl.textContent = "Host cmsgw";
    } else if (source === "byok" || source === "byok_gemini_ai_studio") {
      badgeEl.className = "badge badge-byok";
      badgeEl.textContent = "BYOK 自備金鑰";
    } else if (source === "blocked_byok_required") {
      badgeEl.className = "badge badge-warn";
      badgeEl.textContent = "未設定 BYOK（已阻斷）";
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
        routingAccountBadge.textContent = "需補齊 BYOK 金鑰";
      } else if (llm.source === "byok" || tts.source === "byok_gemini_ai_studio") {
        routingAccountBadge.className = "badge badge-byok";
        routingAccountBadge.textContent = "BYOK 路由啟用中";
      } else {
        routingAccountBadge.className = "badge badge-ok";
        routingAccountBadge.textContent = "Host cmsgw 就緒";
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

  function updateByokModelHint() {
    if (!byokModelRow || !llmProviderEl || !byokModelHint) return;
    const lp = llmProviderEl.value;
    const cred = savedCredsByProvider[lp];
    if (cred && cred.default_model) {
      byokModelHint.textContent = `${lp} 已儲存預設模型：${cred.default_model}（模型欄留空時也會自動使用此模型）`;
      byokModelRow.className = "hint-row";
    } else {
      byokModelHint.textContent = "";
      byokModelRow.className = "hint-row hidden";
    }
  }

  if (llmProviderEl) {
    llmProviderEl.addEventListener("change", updateByokModelHint);
  }
  if (applyByokModelBtn && llmProviderEl && llmModelEl) {
    applyByokModelBtn.addEventListener("click", () => {
      const cred = savedCredsByProvider[llmProviderEl.value];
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

  async function loadCredentials() {
    if (!byokList) return;
    try {
      const data = await apiJson("/api/portal/credentials");
      const creds = data.credentials || [];
      savedCredsByProvider = {};
      byokList.replaceChildren();
      if (creds.length === 0) {
        const p = document.createElement("p");
        p.className = "muted";
        p.textContent = "目前尚未設定任何自備 API 金鑰。";
        byokList.appendChild(p);
        updateByokModelHint();
        return;
      }
      for (const c of creds) {
        savedCredsByProvider[c.provider_id] = c;
        const row = document.createElement("div");
        row.className = "cred-item";
        const info = document.createElement("div");
        const title = document.createElement("strong");
        title.textContent = c.label
          ? `${c.label} · ${c.provider_id} (${c.key_masked})`
          : `${c.provider_id} (${c.key_masked})`;
        const metaParts = [];
        if (c.base_url) metaParts.push(`Endpoint: ${c.base_url}`);
        if (c.default_model) metaParts.push(`預設模型: ${c.default_model}`);
        metaParts.push(`更新於 ${c.updated_at}`);
        const meta = document.createElement("div");
        meta.className = "muted";
        meta.textContent = metaParts.join(" · ");
        info.appendChild(title);
        info.appendChild(meta);

        const rowActions = document.createElement("div");
        rowActions.className = "actions";

        const testBtn = document.createElement("button");
        testBtn.type = "button";
        testBtn.className = "btn btn-sm";
        testBtn.textContent = "測試";
        testBtn.addEventListener("click", () => runByokTest({ provider_id: c.provider_id }));

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "btn btn-danger btn-sm";
        delBtn.textContent = "刪除";
        delBtn.addEventListener("click", async () => {
          const ok = await confirmModal("刪除 API 金鑰", `確定要刪除 ${c.provider_id} 的 BYOK 金鑰嗎？`);
          if (!ok) return;
          try {
            await apiJson(`/api/portal/credentials/${encodeURIComponent(c.provider_id)}`, {
              method: "DELETE",
            });
            setBanner(byokStatus, `已刪除 ${c.provider_id} 金鑰。`);
            await loadCredentials();
            if (selectEl && selectEl.value) {
              await loadDeviceSettings(selectEl.value);
            }
          } catch (err) {
            setBanner(byokStatus, err.message || "刪除金鑰失敗", true);
          }
        });

        rowActions.appendChild(testBtn);
        rowActions.appendChild(delBtn);
        row.appendChild(info);
        row.appendChild(rowActions);
        byokList.appendChild(row);
      }
      updateByokModelHint();
    } catch (err) {
      setBanner(byokStatus, err.message || "載入 BYOK 金鑰失敗", true);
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
        if (provEl) provEl.value = parsed.providerId;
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

  if (byokTestBtn) {
    byokTestBtn.addEventListener("click", () => {
      const providerId = document.getElementById("byok_provider").value;
      const baseUrl = document.getElementById("byok_base_url").value;
      const apiKey = document.getElementById("byok_api_key").value;
      const defaultModel = document.getElementById("byok_default_model").value;
      runByokTest({
        provider_id: providerId,
        base_url: baseUrl,
        api_key: apiKey,
        model: defaultModel,
      });
    });
  }

  if (byokForm) {
    byokForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      setBanner(byokStatus, "");
      const providerId = document.getElementById("byok_provider").value;
      const label = document.getElementById("byok_label").value;
      const baseUrl = document.getElementById("byok_base_url").value;
      const defaultModel = document.getElementById("byok_default_model").value;
      const keyInput = document.getElementById("byok_api_key");
      const apiKey = keyInput.value;
      try {
        const res = await apiJson(`/api/portal/credentials/${encodeURIComponent(providerId)}`, {
          method: "PUT",
          body: JSON.stringify({
            api_key: apiKey,
            base_url: baseUrl,
            label,
            default_model: defaultModel,
          }),
        });
        keyInput.value = "";
        const masked = (res.credential && res.credential.key_masked) || "";
        setBanner(byokStatus, `已加密儲存 ${providerId} 金鑰（${masked}）。`);
        await loadCredentials();
        if (selectEl && selectEl.value) {
          await loadDeviceSettings(selectEl.value);
        }
      } catch (err) {
        setBanner(byokStatus, err.message || "儲存金鑰失敗", true);
      }
    });
    loadCredentials();
  }

  if (previewBtn && previewAudio) {
    previewBtn.addEventListener("click", async () => {
      const voice = getSelectedVoice();
      if (!voice) {
        if (previewStatus) previewStatus.textContent = "請先選擇或輸入 TTS 音色名稱。";
        return;
      }
      const speedVal = Number(document.getElementById("tts_speed").value || 1.0);
      const ttsProvEl = document.getElementById("tts_provider");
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
      const ttsProvEl = document.getElementById("tts_provider");
      if (ttsProvEl) ttsProvEl.value = s.tts_provider || "auto";
      syncVoiceControls(s.tts_voice || "Kore");
      document.getElementById("tts_speed").value = s.tts_speed ?? 1.0;
      if (llmProviderEl) llmProviderEl.value = s.llm_provider || "auto";
      if (llmModelEl) llmModelEl.value = s.llm_model || "";
      document.getElementById("default_county").value = s.default_county || "臺北市";
      document.getElementById("system_prompt").value = s.system_prompt || "";
      document.getElementById("save_history").checked = Boolean(s.save_history);
      if (data.routing) {
        renderRoutingSummary(data.routing);
      }
      updateByokModelHint();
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
    const chosenVoice = getSelectedVoice();
    if (!chosenVoice) {
      setBanner(statusEl, "請選擇或輸入有效的 TTS 音色名稱。", true);
      return;
    }
    const payload = {
      nickname: document.getElementById("nickname").value,
      tts_provider: ttsProvEl ? ttsProvEl.value : "auto",
      tts_voice: chosenVoice,
      tts_speed: Number(document.getElementById("tts_speed").value),
      llm_provider: llmProviderEl ? llmProviderEl.value : "auto",
      llm_model: llmModelEl ? llmModelEl.value : "",
      default_county: document.getElementById("default_county").value,
      system_prompt: document.getElementById("system_prompt").value,
      save_history: document.getElementById("save_history").checked,
    };
    try {
      const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      if (res.routing) {
        renderRoutingSummary(res.routing);
      }
      setBanner(statusEl, "設定已儲存並即時生效（無需重啟服務）。");
    } catch (err) {
      setBanner(statusEl, err.message || "儲存設定失敗", true);
    }
  });

  if (selectEl.value) {
    loadDeviceSettings(selectEl.value);
  }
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

document.addEventListener("DOMContentLoaded", () => {
  bindLogout();
  const page = document.body.getAttribute("data-page") || "";
  if (page === "login") initLoginPage();
  else if (page === "register") initRegisterPage();
  else if (page === "dashboard") initDashboardPage();
  else if (page === "settings") initSettingsPage();
  else if (page === "history") initHistoryPage();
  else if (page === "ytlite") {
    import("/portal/static/ytlite.js?v=5").then(() => {
      if (typeof globalThis.initYtlitePage === "function") {
        globalThis.initYtlitePage({ apiJson, setBanner, confirmModal });
      }
    });
  }
});
