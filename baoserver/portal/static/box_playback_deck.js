/* Compact Now-Playing Remote Deck & Up Next queue drawer mounted in #box-playback-deck (A63). */
(function () {
  const MODE_LABELS = {
    sequential: "順序播放",
    repeat_all: "全部循環",
    repeat_one: "單曲循環",
    shuffle: "隨機播放",
  };
  const MODE_ORDER = ["sequential", "repeat_all", "repeat_one", "shuffle"];

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  globalThis.initBoxPlaybackDeck = function initBoxPlaybackDeck(ctx) {
    const { deckEl, statusEl, apiJson, setBanner, withButtonBusy, onAlarmBound, onStateChange } = ctx;
    if (!deckEl) return null;
    const unifiedTransport = Boolean(ctx.unifiedTransport);
    const runBusy = typeof withButtonBusy === "function" ? withButtonBusy : async (_b, _l, fn) => fn();

    let currentDevid = "";
    let currentSnap = null;
    let playlistsCache = [];
    let evtSrc = null;

    deckEl.replaceChildren();
    const card = el("div", "deck-card");
    const header = el("div", "card-head");
    const titleEl = el("strong", null, "目前尚未播放曲目");
    const stateBadge = el("span", "badge badge-off", "已停止");
    const voiceBadge = Object.assign(el("span", "badge badge-agent hidden", ""), { id: "deck-voice-agent-badge", hidden: true });
    header.appendChild(titleEl);
    header.appendChild(voiceBadge);
    header.appendChild(stateBadge);
    card.appendChild(header);

    const subEl = el("div", "muted", unifiedTransport ? "選擇下方播放清單一鍵投放。" : "選擇下方播放清單一鍵投放，或使用遙控按鈕切換曲目。");
    card.appendChild(subEl);

    const ctrlRow = el("div", "deck-controls");
    const prevBtn = unifiedTransport ? null : Object.assign(el("button", "btn btn-sm", "⏮ 上一首"), { type: "button" });
    const toggleBtn = unifiedTransport ? null : Object.assign(el("button", "btn btn-sm btn-primary", "▶ 播放 / 暫停"), { type: "button" });
    const nextBtn = unifiedTransport ? null : Object.assign(el("button", "btn btn-sm", "⏭ 下一首"), { type: "button" });
    const modeBtn = Object.assign(el("button", "btn btn-sm", "模式：順序播放"), { type: "button" });
    const alarmBtn = Object.assign(el("button", "btn btn-sm", "⏰ 設為鬧鐘鈴聲"), { type: "button" });
    for (const btn of [prevBtn, toggleBtn, nextBtn, modeBtn, alarmBtn]) {
      if (btn) ctrlRow.appendChild(btn);
    }
    card.appendChild(ctrlRow);

    const launchRow = el("div", "deck-controls");
    const plSelect = document.createElement("select");
    plSelect.setAttribute("aria-label", "選擇播放清單");
    plSelect.appendChild(new Option("選擇播放清單快速投放…", ""));
    const launchBtn = Object.assign(el("button", "btn btn-sm btn-primary", "▶ 投放清單"), { type: "button" });
    launchRow.appendChild(plSelect);
    launchRow.appendChild(launchBtn);
    card.appendChild(launchRow);

    const queueDetails = el("details", "legacy-details section-gap-sm");
    const queueSummary = el("summary", null, "待播清單（Up Next · 0 首）");
    const queueList = el("div", "section-gap-sm");
    queueDetails.appendChild(queueSummary);
    queueDetails.appendChild(queueList);
    card.appendChild(queueDetails);
    deckEl.appendChild(card);

    function renderSnapshot(snap) {
      currentSnap = snap || { play_state: "stopped", play_mode: "sequential", tracks: [] };
      const cur = currentSnap.current_track || null;
      const st = currentSnap.play_state || "stopped";
      const mode = currentSnap.play_mode || "sequential";
      titleEl.textContent = cur ? `🎵 ${cur.title}` : "目前尚未播放曲目";
      subEl.textContent = cur
        ? `${cur.author || "YouTube"}${currentSnap.playlist_title ? ` · 清單：${currentSnap.playlist_title}` : ""}`
        : "選擇下方播放清單一鍵投放，或前往 Playback Studio 搜尋曲目。";
      stateBadge.textContent = st === "playing" ? "播放中" : st === "paused" ? "已暫停" : "已停止";
      stateBadge.className = st === "playing" ? "badge badge-ok" : "badge badge-off";
      const vb = Boolean(currentSnap.voice_agent_bound);
      const vn = String(currentSnap.voice_agent_name || "").trim() || "外部代理";
      voiceBadge.textContent = vb ? `MCP 語音代理接管中（${vn}）` : "";
      voiceBadge.className = vb ? "badge badge-agent" : "badge badge-agent hidden";
      voiceBadge.hidden = !vb;
      if (toggleBtn) toggleBtn.textContent = st === "playing" ? "⏸ 暫停" : "▶ 繼續";
      if (typeof onStateChange === "function") onStateChange(currentSnap);
      modeBtn.textContent = `模式：${MODE_LABELS[mode] || mode}`;
      alarmBtn.disabled = !cur;

      const tracks = Array.isArray(currentSnap.tracks) ? currentSnap.tracks : [];
      queueSummary.textContent = `待播清單（Up Next · ${tracks.length} 首）`;
      queueList.replaceChildren();
      if (!tracks.length) {
        queueList.appendChild(el("p", "muted", "佇列目前為空。"));
        return;
      }
      for (const tr of tracks) {
        const row = el("div", "cred-item");
        const label = el("span", null, `${tr.is_current ? "▶ " : `${tr.index + 1}. `}${tr.title}`);
        const jumpBtn = Object.assign(el("button", "btn btn-sm", tr.is_current ? "播放中" : "插播此首"), { type: "button" });
        jumpBtn.disabled = Boolean(tr.is_current);
        jumpBtn.addEventListener("click", () => runAction("jump", { index: tr.index }));
        row.appendChild(label);
        row.appendChild(jumpBtn);
        queueList.appendChild(row);
      }
    }

    async function runAction(action, body) {
      if (!currentDevid) return;
      try {
        const res = await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/playback/${action}`, {
          method: "POST",
          body: JSON.stringify(body || {}),
        });
        if (res && res.playback) renderSnapshot(res.playback);
      } catch (err) {
        if (statusEl) setBanner(statusEl, err.message || "播放控制失敗", true);
      }
    }

    if (prevBtn) prevBtn.addEventListener("click", () => runAction("prev", {}));
    if (nextBtn) nextBtn.addEventListener("click", () => runAction("next", {}));
    if (toggleBtn) {
      toggleBtn.addEventListener("click", () => {
        const st = (currentSnap && currentSnap.play_state) || "stopped";
        return runAction(st === "playing" ? "pause" : "resume", {});
      });
    }
    modeBtn.addEventListener("click", () => {
      const curMode = (currentSnap && currentSnap.play_mode) || "sequential";
      const nextMode = MODE_ORDER[(MODE_ORDER.indexOf(curMode) + 1) % MODE_ORDER.length];
      return runAction("mode", { play_mode: nextMode });
    });
    launchBtn.addEventListener("click", () => runBusy(launchBtn, "投放中…", async () => {
      const pid = plSelect.value;
      if (!pid) return;
      await runAction("play", { playlist_id: pid, index: 0 });
    }));
    alarmBtn.addEventListener("click", () => runBusy(alarmBtn, "設定中…", async () => {
      const cur = currentSnap && currentSnap.current_track;
      if (!currentDevid || !cur || !cur.video_id) return;
      try {
        const res = await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/playback/set-alarm`, {
          method: "POST",
          body: JSON.stringify({ video_id: cur.video_id, title: cur.title, time_hhmm: "07:30", label: cur.title.slice(0, 32) }),
        });
        if (statusEl) setBanner(statusEl, `已將「${cur.title}」設為鬧鐘鈴聲（${(res.alarm && res.alarm.time_hhmm) || "07:30"}）。`);
        if (typeof onAlarmBound === "function") await onAlarmBound(currentDevid);
      } catch (err) {
        if (statusEl) setBanner(statusEl, err.message || "設為鬧鐘鈴聲失敗", true);
      }
    }));

    function connectSse(devid) {
      if (evtSrc && typeof evtSrc.close === "function") evtSrc.close();
      evtSrc = null;
      if (typeof globalThis.EventSource !== "function" || !devid) return;
      try {
        evtSrc = new globalThis.EventSource(`/api/portal/devices/${encodeURIComponent(devid)}/playback/events`);
        evtSrc.addEventListener("snapshot", (ev) => {
          try {
            const parsed = JSON.parse(ev.data || "{}");
            if (parsed.playback) renderSnapshot(parsed.playback);
          } catch { /* ignore malformed event */ }
        });
      } catch { /* fallback to explicit REST fetch */ }
    }

    async function loadForDevice(devid) {
      currentDevid = devid || "";
      if (!currentDevid) return;
      try {
        const [pbRes, plRes] = await Promise.all([
          apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/playback`).catch(() => null),
          apiJson("/api/portal/playlists").catch(() => null),
        ]);
        if (pbRes && pbRes.playback) renderSnapshot(pbRes.playback);
        if (plRes && Array.isArray(plRes.playlists)) {
          playlistsCache = plRes.playlists;
          const prevVal = plSelect.value;
          plSelect.replaceChildren(new Option("選擇播放清單快速投放…", ""));
          for (const pl of playlistsCache) {
            plSelect.appendChild(new Option(`${pl.name}（${pl.item_count || 0}）`, pl.playlist_id));
          }
          if (prevVal) plSelect.value = prevVal;
        }
        connectSse(currentDevid);
      } catch { /* non-fatal deck refresh */ }
    }

    renderSnapshot(null);
    return { loadForDevice, renderSnapshot };
  };
})();
