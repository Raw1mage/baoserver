/* Owner-only /portal/ytlite admin controller using strict DOM APIs. */

function clearEl(el) {
  if (el) el.replaceChildren();
}

function makeBadge(text, clsName) {
  const span = document.createElement("span");
  span.className = `badge ${clsName || ""}`.trim();
  span.textContent = text;
  return span;
}

function formatTs(raw) {
  if (!raw) return "尚無紀錄";
  return String(raw).replace("T", " ").replace("Z", " UTC");
}

function initYtlitePage({ apiJson, setBanner, confirmModal, withButtonBusy }) {
  const statusEl = document.getElementById("ytlite-status");
  const enabledEl = document.getElementById("ytlite-enabled");
  const saveBtn = document.getElementById("ytlite-save-btn");
  const resetBtn = document.getElementById("ytlite-reset-btn");
  const healthEl = document.getElementById("ytlite-health-banner");
  const overrideNoteEl = document.getElementById("ytlite-override-note");
  const tokenBoxEl = document.getElementById("yt-token-status-box");
  const tokenInputEl = document.getElementById("yt-token-input");
  const tokenSaveBtn = document.getElementById("yt-token-save-btn");
  const tokenRevertBtn = document.getElementById("yt-token-revert-btn");
  const probeForm = document.getElementById("ytlite-probe-form");
  const probeResultEl = document.getElementById("ytlite-probe-result");
  const queuesListEl = document.getElementById("ytlite-queues-list");
  const refreshStatusBtn = document.getElementById("ytlite-refresh-status-btn");
  const clearAllBtn = document.getElementById("ytlite-clear-all-btn");
  const auditListEl = document.getElementById("ytlite-audit-list");
  const curationRootEl = document.getElementById("ytlite-curation-root");

  if (!enabledEl) return;
  if (curationRootEl && typeof globalThis.initYtliteCuration === "function") {
    globalThis.initYtliteCuration({ rootEl: curationRootEl, statusEl, apiJson, setBanner, withButtonBusy });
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
    if (!ts.file_configured) {
      fileRow.textContent = "TOML token_file 未設定路徑。";
    } else if (!ts.file_exists) {
      fileRow.textContent = `TOML 檔案不存在：${ts.token_file}`;
    } else if (!ts.file_mode_ok) {
      fileRow.textContent = `TOML 檔案權限或格式異常：${ts.file_error || ts.token_file}`;
    } else {
      fileRow.textContent = `本機檔案就緒：${ts.token_file}`;
    }
    tokenBoxEl.appendChild(fileRow);
  }

  function renderHealthBanner(statusData) {
    clearEl(healthEl);
    const counters = statusData.counters || {};
    const rh = statusData.runtime_health || {};
    const tel = statusData.cache_telemetry || {};
    const cards = [
      { label: "執行狀態", val: enabledEl.checked ? `運作中 (${statusData.engine_mode || "standalone"})` : "已停用 (503)" },
      { label: "yt-dlp / Deno", val: `${rh.yt_dlp_version || "?"} · ${rh.deno_ok ? `deno ${rh.deno_version || "OK"}` : "deno 缺失"}` },
      { label: "CDN 快取 命中/未中/合併", val: `${tel.cache_hits ?? 0} / ${tel.cache_misses ?? 0} / ${tel.coalesced_waiters ?? 0}` },
      { label: "Atom RSS 命中/請求", val: `${tel.rss_cache_hits ?? 0} / ${tel.rss_fetches ?? 0}` },
      { label: "作用中佇列 / Token", val: `${statusData.active_queues ?? 0} / ${statusData.active_tokens ?? 0}` },
      { label: "搜尋成功 / 失敗", val: `${counters.searches_ok ?? 0} / ${counters.searches_err ?? 0}` },
      { label: "串流成功 / 失敗", val: `${counters.streams_ok ?? 0} / ${counters.streams_err ?? 0}` },
      { label: "權限或停用拒絕", val: `${(counters.denials_member ?? 0) + (counters.denials_disabled ?? 0)}` },
      { label: "最後搜尋時間", val: statusData.last_search ? formatTs(statusData.last_search.at) : "尚無" },
    ];
    for (const c of cards) {
      const box = document.createElement("div");
      box.className = "metric-tile";
      const k = document.createElement("div");
      k.className = "muted";
      k.textContent = c.label;
      const v = document.createElement("div");
      v.className = "metric-value";
      v.textContent = String(c.val);
      box.appendChild(k);
      box.appendChild(v);
      healthEl.appendChild(box);
    }
  }

  function renderQueues(statusData) {
    clearEl(queuesListEl);
    const queues = Array.isArray(statusData.queues) ? statusData.queues : [];
    if (!queues.length) {
      const empty = document.createElement("p");
      empty.className = "muted";
      empty.textContent = "目前沒有任何作用中的音箱播放佇列。";
      queuesListEl.appendChild(empty);
      return;
    }
    for (const q of queues) {
      const card = document.createElement("div");
      card.className = "queue-row";

      const head = document.createElement("div");
      head.className = "queue-row-head";
      const title = document.createElement("strong");
      const ownerTag = q.owner_username ? ` (${q.owner_username})` : "";
      title.textContent = `裝置 ${q.devid}${ownerTag} · 第 ${(q.current_index ?? 0) + 1}/${q.track_count} 首 · 剩餘 TTL ${q.remaining_ttl_s}s`;
      const clrBtn = document.createElement("button");
      clrBtn.type = "button";
      clrBtn.className = "btn btn-sm btn-danger";
      clrBtn.textContent = "清除此佇列";
      clrBtn.addEventListener("click", async () => {
        const confirmed = await confirmModal("清除佇列", `確定清除裝置 ${q.devid} 的播放佇列並失效其串流 Token 嗎？`);
        if (!confirmed) return;
        try {
          await apiJson(`/api/portal/admin/ytlite/queues/${encodeURIComponent(q.devid)}/clear`, {
            method: "POST",
            body: "{}",
          });
          setBanner(statusEl, `已清除裝置 ${q.devid} 佇列。`);
          await refreshAll();
        } catch (err) {
          setBanner(statusEl, err.message || "清除佇列失敗", true);
        }
      });
      head.appendChild(title);
      head.appendChild(clrBtn);
      card.appendChild(head);

      const trackList = document.createElement("ul");
      trackList.className = "queue-tracks";
      for (const tr of q.tracks || []) {
        const li = document.createElement("li");
        li.textContent = `${tr.is_current ? "▶ " : ""}${tr.title} — ${tr.author || "未知"} (${tr.length_seconds}s) [${tr.video_id}]`;
        trackList.appendChild(li);
      }
      card.appendChild(trackList);
      queuesListEl.appendChild(card);
    }
  }

  function renderProbeResult(res) {
    clearEl(probeResultEl);
    const box = document.createElement("div");
    box.className = res.ok ? "status-banner ok" : "status-banner err";
    const summaryText = res.ok
      ? `探測成功 (${res.engine_mode || "standalone"}) · HTTP ${res.http_status} · ${res.latency_ms}ms · 過濾後 ${res.result_count} 筆`
      : `探測失敗 (${res.engine_mode || "standalone"}) · HTTP ${res.http_status} · ${res.error_code || "err"}: ${res.error_message || ""}`;
    box.textContent = summaryText;
    probeResultEl.appendChild(box);

    if (res.runtime_health) {
      const rh = res.runtime_health;
      const diagP = document.createElement("p");
      diagP.className = "muted section-gap-sm";
      diagP.textContent = `引擎診斷：yt-dlp=${rh.yt_dlp_version || "?"} · deno=${rh.deno_ok ? rh.deno_version : "missing"} (${rh.deno_bin || "-"})`;
      probeResultEl.appendChild(diagP);
    }

    if (res.rss_probe) {
      const rp = res.rss_probe;
      const rssP = document.createElement("p");
      rssP.className = "muted section-gap-sm";
      rssP.textContent = rp.ok
        ? `Atom RSS (${rp.channel_id}): ${rp.entry_count} 筆 · ${rp.latency_ms}ms`
        : `Atom RSS 失敗 (${rp.channel_id}): ${rp.error_code || "error"} · ${rp.latency_ms}ms`;
      probeResultEl.appendChild(rssP);
    }

    if (res.stream_probe) {
      const sp = document.createElement("p");
      sp.className = "muted section-gap-sm";
      const s = res.stream_probe;
      sp.textContent = s.error_message
        ? `串流 HEAD 失敗 (${s.video_id}): ${s.error_message}`
        : `串流 HEAD (${s.video_id}): HTTP ${s.http_status} · ${s.content_type || ""} · len=${s.content_length ?? "?"} · ranges=${s.accept_ranges || "-"} · ${s.latency_ms}ms`;
      probeResultEl.appendChild(sp);
    }

    const tracks = Array.isArray(res.top_tracks) ? res.top_tracks : [];
    if (tracks.length) {
      const ul = document.createElement("ul");
      ul.className = "queue-tracks";
      for (const tr of tracks) {
        const li = document.createElement("li");
        li.textContent = `${tr.title} — ${tr.author || "未知"} (${tr.length_seconds}s) [${tr.video_id}]`;
        ul.appendChild(li);
      }
      probeResultEl.appendChild(ul);
    }
  }

  function renderAudit(items) {
    clearEl(auditListEl);
    if (!items || !items.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "尚無管理操作稽核紀錄。";
      auditListEl.appendChild(p);
      return;
    }
    for (const item of items) {
      const row = document.createElement("div");
      row.className = "history-item";
      const meta = document.createElement("div");
      meta.className = "history-meta";
      meta.textContent = `${formatTs(item.created_at)} · ${item.actor_username || item.actor_user_id} · ${item.action}`;
      const body = document.createElement("div");
      body.className = "muted";
      body.textContent = JSON.stringify(item.summary || {});
      row.appendChild(meta);
      row.appendChild(body);
      auditListEl.appendChild(row);
    }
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

  async function refreshAll() {
    const [cfgResp, stResp, audResp] = await Promise.all([
      apiJson("/api/portal/admin/ytlite/config"),
      apiJson("/api/portal/admin/ytlite/status"),
      apiJson("/api/portal/admin/ytlite/audit?limit=25"),
    ]);
    populateConfig(cfgResp.config || {}, cfgResp.token_status || {});
    renderHealthBanner(stResp);
    renderQueues(stResp);
    renderAudit(audResp.items || []);
  }

  saveBtn.addEventListener("click", async () => {
    setBanner(statusEl, "");
    try {
      const resp = await apiJson("/api/portal/admin/ytlite/config", {
        method: "PUT",
        body: JSON.stringify(readFormPayload()),
      });
      populateConfig(resp.config || {}, resp.token_status || {});
      setBanner(statusEl, "設定已熱重載套用（無需重啟服務）。");
      await refreshAll();
    } catch (err) {
      setBanner(statusEl, err.message || "儲存設定失敗", true);
    }
  });

  resetBtn.addEventListener("click", async () => {
    const confirmed = await confirmModal("還原 TOML 預設", "確定清除 Portal 覆寫設定並切回本機 Token 檔案模式嗎？");
    if (!confirmed) return;
    try {
      await apiJson("/api/portal/admin/ytlite/config", { method: "DELETE" });
      setBanner(statusEl, "已還原為 baoserver.toml [ytlite] 預設設定。");
      await refreshAll();
    } catch (err) {
      setBanner(statusEl, err.message || "還原失敗", true);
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
      await refreshAll();
    } catch (err) {
      setBanner(statusEl, err.message || "加密儲存 Token 失敗", true);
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
      await refreshAll();
    } catch (err) {
      setBanner(statusEl, err.message || "切回檔案模式失敗", true);
    }
  });

  probeForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    setBanner(statusEl, "");
    try {
      const q = document.getElementById("yt-probe-query").value.trim() || "理財達人秀";
      const rssCid = (document.getElementById("yt-probe-rss-cid") ? document.getElementById("yt-probe-rss-cid").value : "").trim();
      const checkStream = document.getElementById("yt-probe-check-stream").checked;
      const probePayload = { query: q, check_stream: checkStream };
      if (rssCid) probePayload.rss_channel_id = rssCid;
      const res = await apiJson("/api/portal/admin/ytlite/test", {
        method: "POST",
        body: JSON.stringify(probePayload),
      });
      renderProbeResult(res.probe || res);
      await refreshAll();
    } catch (err) {
      setBanner(statusEl, err.message || "探測失敗", true);
    }
  });

  refreshStatusBtn.addEventListener("click", async () => {
    try {
      await refreshAll();
      setBanner(statusEl, "監控狀態已更新。");
    } catch (err) {
      setBanner(statusEl, err.message || "更新失敗", true);
    }
  });

  clearAllBtn.addEventListener("click", async () => {
    const confirmed = await confirmModal("清除全部佇列", "確定清除所有音箱的播放佇列並立即失效全部串流 Token 嗎？");
    if (!confirmed) return;
    try {
      await apiJson("/api/portal/admin/ytlite/queues/clear", { method: "POST", body: "{}" });
      setBanner(statusEl, "已清除全部音箱播放佇列。");
      await refreshAll();
    } catch (err) {
      setBanner(statusEl, err.message || "清除全部佇列失敗", true);
    }
  });

  refreshAll().catch((err) => setBanner(statusEl, err.message || "初始化 ytlite 控制頁失敗", true));
}

globalThis.initYtlitePage = initYtlitePage;
