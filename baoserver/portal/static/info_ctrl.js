/* Controller for /portal/info: consolidated read-only device telemetry (#devices) & owner media ops (#media). */
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function formatTs(raw) {
    if (!raw) return "尚無紀錄";
    return String(raw).replace("T", " ").replace("Z", " UTC");
  }

  function setVisible(node, visible) {
    if (!node) return;
    node.hidden = !visible;
    if (visible && node.classList) node.classList.remove("hidden");
    else if (node.classList) node.classList.add("hidden");
  }

  function applyInfoTab(sec, pushUrl = false) {
    const devWrap = document.getElementById("devices");
    const medWrap = document.getElementById("media");
    if (!devWrap) return;
    const wantMedia = Boolean(medWrap) && sec === "media";
    setVisible(devWrap, !wantMedia);
    if (medWrap) setVisible(medWrap, wantMedia);
    if (typeof document.querySelectorAll === "function") {
      document.querySelectorAll("#info-tabs .portal-tab-btn").forEach((btn) => {
        const active = btn.getAttribute("data-info-tab") === (wantMedia ? "media" : "devices");
        btn.setAttribute("aria-selected", active ? "true" : "false");
        btn.setAttribute("tabindex", active ? "0" : "-1");
      });
    }
    const h1 = typeof document.querySelector === "function" ? document.querySelector("main.container > h1") : null;
    if (h1) h1.textContent = wantMedia ? "媒體服務健康與佇列監控" : "裝置連線與效能統計";
    if (pushUrl && typeof window !== "undefined" && window.history && typeof window.history.replaceState === "function") {
      window.history.replaceState(null, "", `/portal/info#${wantMedia ? "media" : "devices"}`);
    }
    if (typeof window !== "undefined" && typeof window.scrollTo === "function") {
      window.scrollTo(0, 0);
      if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => window.scrollTo(0, 0));
      if (typeof setTimeout === "function") setTimeout(() => window.scrollTo(0, 0), 0);
    }
  }

  function syncInfoHashSection() {
    const hash = (typeof window !== "undefined" && window.location && window.location.hash) || "";
    const search = (typeof window !== "undefined" && window.location && window.location.search) || "";
    const target = (hash === "#media" || search.includes("section=media")) ? "media" : "devices";
    applyInfoTab(target, false);
  }

  globalThis.syncInfoHashSection = syncInfoHashSection;

  function initInfoPage(deps) {
    const common = globalThis.BaoPortalCommon || {};
    const apiJson = (deps && deps.apiJson) || common.apiJson;
    const setBanner = (deps && deps.setBanner) || common.setBanner;
    const confirmModal = (deps && deps.confirmModal) || common.confirmModal;

    const statusEl = document.getElementById("info-status"), selectEl = document.getElementById("device-select");
    const refreshDevBtn = document.getElementById("info-refresh-btn"), telemetryDl = document.getElementById("info-telemetry-list");
    const mqttBadge = document.getElementById("mqtt-online-badge"), mqttMeta = document.getElementById("mqtt-status-meta");
    const rAcct = document.getElementById("routing-account-badge"), rLlmBadge = document.getElementById("routing-llm-badge");
    const rLlmSrc = document.getElementById("routing-llm-source"), rLlmModel = document.getElementById("routing-llm-model");
    const rTtsBadge = document.getElementById("routing-tts-badge"), rTtsSrc = document.getElementById("routing-tts-source");
    const rTtsVoice = document.getElementById("routing-tts-voice"), mediaWrap = document.getElementById("media");
    const healthEl = document.getElementById("ytlite-health-banner"), nfsEl = document.getElementById("info-nfs-cache-status");
    const queuesEl = document.getElementById("ytlite-queues-list"), auditEl = document.getElementById("ytlite-audit-list");
    const probeForm = document.getElementById("ytlite-probe-form"), probeOut = document.getElementById("ytlite-probe-result");
    const refreshMedBtn = document.getElementById("ytlite-refresh-status-btn"), clearAllBtn = document.getElementById("ytlite-clear-all-btn");

    syncInfoHashSection();
    if (typeof document.querySelectorAll === "function") {
      const tabs = Array.from(document.querySelectorAll("#info-tabs .portal-tab-btn") || []);
      tabs.forEach((btn, idx) => {
        btn.addEventListener("click", () => applyInfoTab(btn.getAttribute("data-info-tab") || "devices", true));
        btn.addEventListener("keydown", (ev) => {
          const next = ev.key === "ArrowRight" ? (idx + 1) % tabs.length : ev.key === "ArrowLeft" ? (idx - 1 + tabs.length) % tabs.length : -1;
          if (next >= 0) { ev.preventDefault(); tabs[next].click(); if (typeof tabs[next].focus === "function") tabs[next].focus(); }
        });
      });
    }
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("hashchange", syncInfoHashSection);
    }

    function applyBadge(node, cls, text) {
      if (!node) return;
      node.className = cls;
      node.textContent = text;
    }

    function applyRoutingBadge(node, source) {
      const map = {
        zero_ai: ["badge badge-off", "Zero-AI 純本機"],
        sherpa_local: ["badge badge-ok", "Sherpa 離線 TTS"],
        host_cmsgw: ["badge badge-ok", "Host cmsgw"],
        blocked_byok_required: ["badge badge-warn", "未設定金鑰（已阻斷）"],
      };
      const byok = source === "byok" || source === "byok_gemini_ai_studio" || source === "slot";
      const [cls, txt] = byok ? ["badge badge-byok", "Vault 自備槽位"] : (map[source] || ["badge badge-off", source || "未知"]);
      applyBadge(node, cls, txt);
    }

    function renderRouting(routing) {
      const llm = (routing && routing.llm) || {}, tts = (routing && routing.tts) || {};
      if (llm.source === "blocked_byok_required" || tts.source === "blocked_byok_required") applyBadge(rAcct, "badge badge-warn", "需設定憑證槽位");
      else if (llm.source === "zero_ai") applyBadge(rAcct, "badge badge-off", "Zero-AI 純本機模式");
      else if (llm.source === "byok" || tts.source === "byok_gemini_ai_studio" || tts.source === "slot") applyBadge(rAcct, "badge badge-byok", "Vault 槽位路由啟用中");
      else applyBadge(rAcct, "badge badge-ok", "本地語音 / 預設就緒");
      applyRoutingBadge(rLlmBadge, llm.source);
      if (rLlmSrc) rLlmSrc.textContent = llm.account_label || "尚未讀取 LLM 路由資訊";
      if (rLlmModel) rLlmModel.textContent = llm.model ? `目前模型：${llm.model}（Provider: ${llm.provider_id || "-"}）` : `Provider: ${llm.provider_id || "-"}`;
      applyRoutingBadge(rTtsBadge, tts.source);
      if (rTtsSrc) rTtsSrc.textContent = tts.account_label || "尚未讀取 TTS 路由資訊";
      if (rTtsVoice) rTtsVoice.textContent = `音色：${tts.voice || "Kore"} · 語速：${tts.speed ?? 1.0} · 模型：${tts.model || "-"}`;
    }

    function renderTelemetry(dev, mqtt) {
      if (mqtt) {
        const online = Boolean(mqtt.online), sub = Object.prototype.hasOwnProperty.call(mqtt, "subscribed") ? Boolean(mqtt.subscribed) : online;
        if (online && sub) applyBadge(mqttBadge, "badge badge-ok", "線上 · MQTT :1883");
        else if (online) applyBadge(mqttBadge, "badge badge-warn", "線上 · 推播未訂閱");
        else applyBadge(mqttBadge, "badge badge-off", "離線");
        if (mqttMeta) {
          const sanTxt = mqtt.tls_san && mqtt.tls_san.ok ? "SAN 憑證相符" : "請確認 TLS SAN 與 DNS";
          mqttMeta.textContent = `主題：${mqtt.sub_topic || "-"} · 主機：${mqtt.endpoint_host || ""}（${sanTxt}）· 最近心跳：${mqtt.last_seen_at || "尚無紀錄"}`;
        }
      }
      if (!telemetryDl) return;
      telemetryDl.replaceChildren();
      const pairs = dev
        ? [["裝置 ID", dev.devid || "-"], ["最後互動", dev.last_turn_at || "尚無"], ["累計對話", String(dev.total_turns ?? 0)], ["錯誤次數", String(dev.error_count ?? 0)], ["延遲 P50 / P95", `${dev.p50_ms ?? 0} ms / ${dev.p95_ms ?? 0} ms`]]
        : [["狀態", "尚無已綁定音箱"]];
      for (const [k, v] of pairs) { telemetryDl.appendChild(el("dt", null, k)); telemetryDl.appendChild(el("dd", null, v)); }
    }

    async function loadDeviceInfo(devid) {
      if (!devid) {
        renderTelemetry(null, null);
        return;
      }
      try {
        const [stRes, setRes, mqRes] = await Promise.all([
          apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/status`),
          apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`).catch(() => null),
          apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/mqtt/status`).catch(() => null),
        ]);
        if (setRes && setRes.routing) renderRouting(setRes.routing);
        renderTelemetry(stRes && stRes.device, mqRes && mqRes.mqtt);
      } catch (err) {
        setBanner(statusEl, (err && err.message) || "讀取裝置系統資訊失敗", true);
      }
    }

    function renderMetricTiles(target, tiles) {
      if (!target) return;
      target.replaceChildren();
      for (const [k, v] of tiles) {
        const box = el("div", "metric-tile");
        box.appendChild(el("div", "muted", k));
        box.appendChild(el("div", "metric-value", String(v)));
        target.appendChild(box);
      }
    }

    function renderMediaQueues(statusData) {
      if (!queuesEl) return;
      queuesEl.replaceChildren();
      const queues = Array.isArray(statusData && statusData.queues) ? statusData.queues : [];
      if (!queues.length) {
        queuesEl.appendChild(el("p", "muted", "目前沒有任何作用中的音箱播放佇列。"));
        return;
      }
      for (const q of queues) {
        const card = el("div", "queue-row");
        const head = el("div", "queue-row-head");
        const ownerTag = q.owner_username ? ` (${q.owner_username})` : "";
        head.appendChild(el("strong", null, `裝置 ${q.devid}${ownerTag} · 第 ${(q.current_index ?? 0) + 1}/${q.track_count} 首 · 剩餘 TTL ${q.remaining_ttl_s}s`));
        const clrBtn = Object.assign(el("button", "btn btn-sm btn-danger", "清除此佇列"), { type: "button" });
        clrBtn.addEventListener("click", async () => {
          if (!await confirmModal("清除佇列", `確定清除裝置 ${q.devid} 的播放佇列並失效其串流 Token 嗎？`)) return;
          await apiJson(`/api/portal/admin/ytlite/queues/${encodeURIComponent(q.devid)}/clear`, { method: "POST", body: "{}" });
          setBanner(statusEl, `已清除裝置 ${q.devid} 佇列。`);
          await loadMediaInfo();
        });
        head.appendChild(clrBtn);
        card.appendChild(head);
        queuesEl.appendChild(card);
      }
    }

    async function loadMediaInfo() {
      if (!mediaWrap) return;
      try {
        const [stRes, audRes, nfsRes] = await Promise.all([
          apiJson("/api/portal/admin/ytlite/status"),
          apiJson("/api/portal/admin/ytlite/audit?limit=25"),
          apiJson("/api/portal/media/cache/status").catch(() => null),
        ]);
        const counters = (stRes && stRes.counters) || {};
        const rh = (stRes && stRes.runtime_health) || {};
        const tel = (stRes && stRes.cache_telemetry) || {};
        renderMetricTiles(healthEl, [
          ["執行狀態", stRes && stRes.enabled ? `運作中 (${stRes.engine_mode || "standalone"})` : "已停用 (503)"],
          ["yt-dlp / Deno", `${rh.yt_dlp_version || "?"} · ${rh.deno_ok ? `deno ${rh.deno_version || "OK"}` : "deno 缺失"}`],
          ["CDN 快取 命中/未中/合併", `${tel.cache_hits ?? 0} / ${tel.cache_misses ?? 0} / ${tel.coalesced_waiters ?? 0}`],
          ["Atom RSS 命中/請求", `${tel.rss_cache_hits ?? 0} / ${tel.rss_fetches ?? 0}`],
          ["作用中佇列 / Token", `${stRes.active_queues ?? 0} / ${stRes.active_tokens ?? 0}`],
          ["搜尋 / 串流成功數", `${counters.searches_ok ?? 0} / ${counters.streams_ok ?? 0}`],
          ["權限或停用拒絕", String((counters.denials_member ?? 0) + (counters.denials_disabled ?? 0))],
          ["最後搜尋時間", stRes && stRes.last_search ? formatTs(stRes.last_search.at) : "尚無"],
        ]);
        if (nfsRes) {
          const mbUsed = ((nfsRes.unpinned_bytes || 0) / 1048576).toFixed(1);
          const mbMax = ((nfsRes.max_unpinned_bytes || 0) / 1048576).toFixed(0);
          renderMetricTiles(nfsEl, [
            ["NFS 掛載狀態", nfsRes.mounted ? "已掛載" : (nfsRes.configured ? "未掛載" : "未設定")],
            ["已就緒 / 釘選曲目", `${nfsRes.ready_count ?? 0} / ${nfsRes.pinned_count ?? 0}`],
            ["未釘選快取空間", `${mbUsed} / ${mbMax} MiB`],
            ["背景下載中", String(nfsRes.inflight_count ?? 0)],
          ]);
        }
        renderMediaQueues(stRes);
        if (auditEl) {
          auditEl.replaceChildren();
          const items = (audRes && audRes.items) || [];
          if (!items.length) auditEl.appendChild(el("p", "muted", "尚無管理操作稽核紀錄。"));
          for (const item of items) {
            const row = el("div", "history-item");
            row.appendChild(el("div", "history-meta", `${formatTs(item.created_at)} · ${item.actor_username || item.actor_user_id} · ${item.action}`));
            row.appendChild(el("div", "muted", JSON.stringify(item.summary || {})));
            auditEl.appendChild(row);
          }
        }
      } catch (err) {
        setBanner(statusEl, (err && err.message) || "讀取媒體系統資訊失敗", true);
      }
    }

    if (selectEl) {
      selectEl.addEventListener("change", () => loadDeviceInfo(selectEl.value));
      if (selectEl.value) loadDeviceInfo(selectEl.value);
      else renderTelemetry(null, null);
    }
    if (refreshDevBtn) refreshDevBtn.addEventListener("click", () => loadDeviceInfo(selectEl ? selectEl.value : ""));
    if (refreshMedBtn) refreshMedBtn.addEventListener("click", () => loadMediaInfo());
    if (clearAllBtn) {
      clearAllBtn.addEventListener("click", async () => {
        if (!await confirmModal("清除全部佇列", "確定清除所有音箱的播放佇列並立即失效全部串流 Token 嗎？")) return;
        await apiJson("/api/portal/admin/ytlite/queues/clear", { method: "POST", body: "{}" });
        setBanner(statusEl, "已清除全部音箱播放佇列。");
        await loadMediaInfo();
      });
    }
    if (probeForm) {
      probeForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const q = (document.getElementById("yt-probe-query") || {}).value || "理財達人秀";
        const rssCid = ((document.getElementById("yt-probe-rss-cid") || {}).value || "").trim();
        const checkStream = Boolean((document.getElementById("yt-probe-check-stream") || {}).checked);
        const payload = { query: q.trim() || "理財達人秀", check_stream: checkStream };
        if (rssCid) payload.rss_channel_id = rssCid;
        try {
          const res = await apiJson("/api/portal/admin/ytlite/test", { method: "POST", body: JSON.stringify(payload) });
          const p = res.probe || res;
          if (probeOut) {
            probeOut.replaceChildren();
            probeOut.appendChild(el("div", p.ok ? "status-banner ok" : "status-banner err", p.ok ? `探測成功 · HTTP ${p.http_status} · ${p.latency_ms}ms · ${p.result_count} 筆` : `探測失敗 · ${p.error_code || "err"}: ${p.error_message || ""}`));
          }
          await loadMediaInfo();
        } catch (err) {
          setBanner(statusEl, (err && err.message) || "探測失敗", true);
        }
      });
    }
    if (mediaWrap) loadMediaInfo();
  }

  globalThis.initInfoPage = initInfoPage;
})();
