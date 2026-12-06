/* Owner-only /portal/ytlite engine config & token controller using strict DOM APIs. */

function clearEl(el) {
  if (el) el.replaceChildren();
}

function makeBadge(text, clsName) {
  const span = document.createElement("span");
  span.className = `badge ${clsName || ""}`.trim();
  span.textContent = text;
  return span;
}

function initYtlitePage({ apiJson, setBanner, confirmModal }) {
  const statusEl = document.getElementById("ytlite-status");
  const enabledEl = document.getElementById("ytlite-enabled");
  const saveBtn = document.getElementById("ytlite-save-btn");
  const resetBtn = document.getElementById("ytlite-reset-btn");
  const overrideNoteEl = document.getElementById("ytlite-override-note");
  const tokenBoxEl = document.getElementById("yt-token-status-box");
  const tokenInputEl = document.getElementById("yt-token-input");
  const tokenSaveBtn = document.getElementById("yt-token-save-btn");
  const tokenRevertBtn = document.getElementById("yt-token-revert-btn");

  if (!enabledEl) return;
  if (typeof window !== "undefined" && window.location && window.location.hash === "#config" && typeof window.scrollTo === "function") {
    window.scrollTo(0, 0);
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => window.scrollTo(0, 0));
    if (typeof setTimeout === "function") setTimeout(() => window.scrollTo(0, 0), 0);
  }

  function renderTokenStatus(ts) {
    clearEl(tokenBoxEl);
    const modeRow = document.createElement("div");
    modeRow.className = "hint-row";
    const isEnc = ts.token_mode === "portal_encrypted";
    modeRow.appendChild(makeBadge(isEnc ? "模式：Portal AES-256-GCM 覆寫" : "模式：本機 Token 檔案", isEnc ? "badge-byok" : "badge-ok"));
    if (ts.token_masked) {
      const hint = document.createElement("span");
      hint.className = "muted";
      hint.textContent = `金鑰遮罩提示：${ts.token_masked}`;
      modeRow.appendChild(hint);
    }
    tokenBoxEl.appendChild(modeRow);

    const fileRow = document.createElement("p");
    fileRow.className = "muted section-gap-sm";
    if (!ts.file_configured) fileRow.textContent = "TOML token_file 未設定路徑。";
    else if (!ts.file_exists) fileRow.textContent = `TOML 檔案不存在：${ts.token_file}`;
    else if (!ts.file_mode_ok) fileRow.textContent = `TOML 檔案權限或格式異常：${ts.file_error || ts.token_file}`;
    else fileRow.textContent = `本機檔案就緒：${ts.token_file}`;
    tokenBoxEl.appendChild(fileRow);
  }

  function populateConfig(cfg, tokenStatus) {
    enabledEl.checked = Boolean(cfg.enabled);
    document.getElementById("yt-engine-mode").value = cfg.engine_mode || "standalone";
    document.getElementById("yt-base-url").value = cfg.base_url || "";
    document.getElementById("yt-invidious-api-url").value = cfg.invidious_api_url || "";
    document.getElementById("yt-public-base-url").value = cfg.public_base_url || "";
    document.getElementById("yt-deno-bin").value = cfg.deno_bin ?? "/usr/local/bin/deno";
    document.getElementById("yt-ytdlp-cache-ttl-s").value = String(cfg.ytdlp_cache_ttl_s ?? 600);
    document.getElementById("yt-rss-cache-ttl-s").value = String(cfg.rss_cache_ttl_s ?? 300);
    document.getElementById("yt-rss-timeout-s").value = String(cfg.rss_timeout_s ?? 8);
    document.getElementById("yt-member-access").value = cfg.member_access || "owner_only";
    document.getElementById("yt-timeout-s").value = String(cfg.timeout_s ?? 10);
    document.getElementById("yt-search-limit").value = String(cfg.search_limit ?? 5);
    document.getElementById("yt-queue-ttl-s").value = String(cfg.queue_ttl_s ?? 7200);
    document.getElementById("yt-min-duration-s").value = String(cfg.min_duration_s ?? 0);
    document.getElementById("yt-max-duration-s").value = String(cfg.max_duration_s ?? 0);
    document.getElementById("yt-probe-rpm").value = String(cfg.probe_rate_limit_rpm ?? 10);
    document.getElementById("yt-max-devices").value = String(cfg.max_queue_devices ?? 256);
    document.getElementById("yt-max-tokens").value = String(cfg.max_queue_tokens ?? 4096);
    document.getElementById("yt-skip-live").checked = Boolean(cfg.skip_live);
    document.getElementById("yt-auto-next-enabled").checked = Boolean(cfg.auto_next_enabled);
    document.getElementById("yt-announce-track-title").checked = Boolean(cfg.announce_track_title);

    const overrides = Array.isArray(cfg.overridden_fields) ? cfg.overridden_fields : [];
    overrideNoteEl.textContent = overrides.length
      ? `目前由 Portal SQLite 覆寫欄位：${overrides.join(", ")}`
      : "目前完全沿用 baoserver.toml [ytlite] 預設參數。";
    renderTokenStatus(tokenStatus || {});
  }

  function readFormPayload() {
    return {
      enabled: enabledEl.checked,
      engine_mode: document.getElementById("yt-engine-mode").value,
      base_url: document.getElementById("yt-base-url").value.trim(),
      invidious_api_url: document.getElementById("yt-invidious-api-url").value.trim(),
      public_base_url: document.getElementById("yt-public-base-url").value.trim(),
      deno_bin: document.getElementById("yt-deno-bin").value.trim(),
      ytdlp_cache_ttl_s: Number.parseInt(document.getElementById("yt-ytdlp-cache-ttl-s").value, 10),
      rss_cache_ttl_s: Number.parseInt(document.getElementById("yt-rss-cache-ttl-s").value, 10),
      rss_timeout_s: Number(document.getElementById("yt-rss-timeout-s").value),
      member_access: document.getElementById("yt-member-access").value,
      timeout_s: Number(document.getElementById("yt-timeout-s").value),
      search_limit: Number.parseInt(document.getElementById("yt-search-limit").value, 10),
      queue_ttl_s: Number.parseInt(document.getElementById("yt-queue-ttl-s").value, 10),
      min_duration_s: Number.parseInt(document.getElementById("yt-min-duration-s").value, 10),
      max_duration_s: Number.parseInt(document.getElementById("yt-max-duration-s").value, 10),
      probe_rate_limit_rpm: Number.parseInt(document.getElementById("yt-probe-rpm").value, 10),
      max_queue_devices: Number.parseInt(document.getElementById("yt-max-devices").value, 10),
      max_queue_tokens: Number.parseInt(document.getElementById("yt-max-tokens").value, 10),
      skip_live: document.getElementById("yt-skip-live").checked,
      auto_next_enabled: document.getElementById("yt-auto-next-enabled").checked,
      announce_track_title: document.getElementById("yt-announce-track-title").checked,
    };
  }

  async function refreshConfig() {
    const cfgResp = await apiJson("/api/portal/admin/ytlite/config");
    populateConfig(cfgResp.config || {}, cfgResp.token_status || {});
  }

  saveBtn.addEventListener("click", async () => {
    setBanner(statusEl, "");
    try {
      const resp = await apiJson("/api/portal/admin/ytlite/config", { method: "PUT", body: JSON.stringify(readFormPayload()) });
      populateConfig(resp.config || {}, resp.token_status || {});
      setBanner(statusEl, "設定已熱重載套用（無需重啟服務）。");
    } catch (err) {
      setBanner(statusEl, (err && err.message) || "儲存設定失敗", true);
    }
  });

  resetBtn.addEventListener("click", async () => {
    const confirmed = await confirmModal("還原 TOML 預設", "確定清除 Portal 覆寫設定並切回本機 Token 檔案模式嗎？");
    if (!confirmed) return;
    try {
      const resp = await apiJson("/api/portal/admin/ytlite/config", { method: "DELETE" });
      populateConfig(resp.config || {}, resp.token_status || {});
      setBanner(statusEl, "已還原為 baoserver.toml [ytlite] 預設設定。");
    } catch (err) {
      setBanner(statusEl, (err && err.message) || "還原失敗", true);
    }
  });

  tokenSaveBtn.addEventListener("click", async () => {
    const raw = (tokenInputEl.value || "").trim();
    if (!raw) {
      setBanner(statusEl, "請先輸入 Bearer Token。", true);
      return;
    }
    try {
      const resp = await apiJson("/api/portal/admin/ytlite/config", {
        method: "PATCH",
        body: JSON.stringify({ token_mode: "portal_encrypted", bearer_token: raw }),
      });
      tokenInputEl.value = "";
      populateConfig(resp.config || {}, resp.token_status || {});
      setBanner(statusEl, "Bearer Token 已使用 AES-256-GCM 加密儲存並立即生效。");
    } catch (err) {
      setBanner(statusEl, (err && err.message) || "加密儲存 Token 失敗", true);
    }
  });

  tokenRevertBtn.addEventListener("click", async () => {
    const confirmed = await confirmModal("切回本機檔案模式", "確定刪除資料庫加密覆寫金鑰並改讀 token_file 嗎？");
    if (!confirmed) return;
    try {
      const resp = await apiJson("/api/portal/admin/ytlite/config", {
        method: "PATCH",
        body: JSON.stringify({ revert_token_to_file: true }),
      });
      populateConfig(resp.config || {}, resp.token_status || {});
      setBanner(statusEl, "已切回本機 token_file 模式。");
    } catch (err) {
      setBanner(statusEl, (err && err.message) || "切回檔案模式失敗", true);
    }
  });

  refreshConfig().catch((err) => setBanner(statusEl, (err && err.message) || "初始化 ytlite 設定頁失敗", true));
}

globalThis.initYtlitePage = initYtlitePage;
