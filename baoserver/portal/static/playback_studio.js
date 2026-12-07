/* Pro Playback Studio: multi-playlists, tracklist reorder/multi-select batch bar, Discovery & History (A63). */
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  const ic = () => globalThis.BaoPortalIcons || null;
  function setBtn(btn, iconName, lbl, sz = 16) {
    const api = ic();
    if (api && typeof api.setIconButton === "function") return api.setIconButton(btn, iconName, lbl, sz);
    btn.textContent = lbl || ""; return btn;
  }
  function attachTip(btn, lbl) {
    const api = ic();
    if (api && typeof api.attachTooltip === "function") return api.attachTooltip(btn, lbl);
    btn.setAttribute("aria-label", lbl); btn.setAttribute("data-tooltip", lbl); return btn;
  }

  function fmtDur(sec) {
    const n = Math.max(0, Number(sec) || 0);
    if (!n) return "-";
    const m = Math.floor(n / 60), s = n % 60;
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  globalThis.initPlaybackStudio = function initPlaybackStudio(ctx) {
    const { statusEl, apiJson, setBanner, confirmModal, withButtonBusy, getActiveDevid } = ctx;
    const runBusy = typeof withButtonBusy === "function" ? withButtonBusy : async (_b, _l, fn) => fn();
    const plRoot = document.getElementById("studio-playlists-root");
    const discRoot = document.getElementById("studio-discover-root");
    const histRoot = document.getElementById("studio-history-root");

    const VALID_VID_RX = /^[A-Za-z0-9_-]{6,32}$/;
    const HISTORY_NEW_SENTINEL = "__new__";

    let playlists = [], activePlaylist = null, discoveryTracks = [], omniCtrl = null;
    const selectedIndices = new Set(), seqMap = new Map(), bootMap = new Map();
    let lastAnchorIdx = -1, selectModeActive = false;
    let omniHost = null, plBody = null, activeToastTrack = null;
    let historyItems = [], historyLoaded = false, historyError = false, historyTargetPid = "", historyNewPlDraft = "";

    function currentTrackFromSnap(pb) {
      if (!pb || typeof pb !== "object") return null;
      const tracks = Array.isArray(pb.tracks) ? pb.tracks : [];
      const curIdx = typeof pb.current_index === "number" ? pb.current_index : -1;
      return pb.current_track || (curIdx >= 0 && tracks[curIdx]) || null;
    }

    function syncToastWithPlayback(devid, pb) {
      if (!activeToastTrack) return;
      if (devid && activeToastTrack.devid && devid !== activeToastTrack.devid) return;
      if (!pb || typeof pb !== "object") return;
      const playState = String(pb.play_state || "").toLowerCase();
      if (playState === "idle" || playState === "stopped" || playState === "paused" || playState === "error") {
        activeToastTrack = null;
        setBanner(statusEl, "");
        return;
      }
      const cur = currentTrackFromSnap(pb);
      const curVid = cur ? String(cur.video_id || "") : "";
      const curTitle = cur ? String(cur.title || "") : "";
      const toastedVid = String(activeToastTrack.video_id || "");
      const toastedTitle = String(activeToastTrack.title || "");
      const diffVid = toastedVid && curVid && curVid !== toastedVid;
      const diffTitle = toastedTitle && curTitle && curTitle !== toastedTitle;
      if (cur && (diffVid || (!curVid && diffTitle))) {
        activeToastTrack = null;
        setBanner(statusEl, "");
      }
    }

    function shouldApplyPlayback(devid, playback, bootIdRaw = "") {
      const seqRaw = playback && playback.state_seq;
      if (seqRaw === undefined || seqRaw === null) return true;
      const seq = Number(seqRaw);
      if (!Number.isFinite(seq) || seq < 0) return true;
      const dev = devid || "_default";
      const bootId = String(bootIdRaw || (playback && playback.server_boot_id) || "");
      const prevBoot = bootMap.get(dev) || "";
      if (bootId && prevBoot && bootId !== prevBoot) {
        bootMap.set(dev, bootId);
        seqMap.set(dev, seq);
        return true;
      }
      if (bootId && !prevBoot) bootMap.set(dev, bootId);
      const prevSeq = seqMap.has(dev) ? seqMap.get(dev) : -1;
      if (seq <= prevSeq) return false;
      seqMap.set(dev, seq);
      return true;
    }

    function emitPlaybackUpdated(devid, res) {
      const pb = res && res.playback;
      const bootId = (res && res.server_boot_id) || (pb && pb.server_boot_id) || "";
      if (pb && !shouldApplyPlayback(devid, pb, bootId)) return false;
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof globalThis.CustomEvent === "function") {
        window.dispatchEvent(new globalThis.CustomEvent("bao:playback-updated", { detail: { devid, playback: pb, server_boot_id: bootId } }));
      } else if (globalThis.BaoGlobalDock && pb) {
        globalThis.BaoGlobalDock.renderSnapshot(pb, bootId);
      }
      return true;
    }

    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("bao:playback-updated", (ev) => {
        const det = (ev && ev.detail) || {};
        if (det.devid && det.playback) {
          if (shouldApplyPlayback(det.devid, det.playback, det.server_boot_id)) {
            syncToastWithPlayback(det.devid, det.playback);
          }
        }
      });
      window.addEventListener("bao:device-telemetry", (ev) => {
        const det = (ev && ev.detail) || {};
        if (det.devid && det.playback) {
          shouldApplyPlayback(det.devid, det.playback, det.server_boot_id);
          syncToastWithPlayback(det.devid, det.playback);
        }
      });
    }

    const previewInBrowser = (tr, list = null, idx = 0) => {
      const dock = globalThis.BaoGlobalDock || globalThis.BaoStickyPlayer;
      if (dock && typeof dock.playBrowserTrack === "function") {
        dock.playBrowserTrack(tr, list, idx);
      }
    };

    async function speakerPlay(payload) {
      const devid = getActiveDevid();
      if (!devid) { setBanner(statusEl, "請先配對並選擇要投放的音箱。", true); return; }
      try {
        const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/play`, { method: "POST", body: JSON.stringify(payload) });
        const playedTrack = (res && res.track) || currentTrackFromSnap(res && res.playback) || null;
        emitPlaybackUpdated(devid, res);
        activeToastTrack = {
          devid,
          video_id: (playedTrack && playedTrack.video_id) || (payload && payload.video_id) || "",
          title: (playedTrack && playedTrack.title) || (payload && payload.title) || "",
        };
        setBanner(statusEl, `已投放「${(res.track && res.track.title) || activeToastTrack.title || ""}」至音箱。`);
      } catch (err) {
        activeToastTrack = null;
        setBanner(statusEl, err.message || "投放音箱失敗", true);
      }
    }

    async function setTrackAsAlarm(tr) {
      const devid = getActiveDevid();
      if (!devid) { setBanner(statusEl, "請先選擇要設定鬧鐘的音箱。", true); return; }
      try {
        const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/set-alarm`, {
          method: "POST", body: JSON.stringify({ video_id: tr.video_id, title: tr.title, time_hhmm: "07:30", label: String(tr.title || "").slice(0, 32) }),
        });
        setBanner(statusEl, `已將「${tr.title}」設為音箱鬧鐘鈴聲（${(res.alarm && res.alarm.time_hhmm) || "07:30"}）。`);
      } catch (err) {
        setBanner(statusEl, err.message || "設定鬧鐘鈴聲失敗", true);
      }
    }

    async function reloadPlaylists(selectPid = "") {
      if (!plRoot) return;
      try {
        const res = await apiJson("/api/portal/playlists");
        playlists = Array.isArray(res.playlists) ? res.playlists : [];
        const targetPid = selectPid || (activePlaylist && activePlaylist.playlist_id) || (playlists[0] && playlists[0].playlist_id) || "";
        if (targetPid && playlists.some((p) => p.playlist_id === targetPid)) {
          const det = await apiJson(`/api/portal/playlists/${encodeURIComponent(targetPid)}`);
          activePlaylist = det.playlist || null;
        } else {
          activePlaylist = null;
        }
        selectedIndices.clear(); lastAnchorIdx = -1;
        renderStudioPlaylists();
        if (historyLoaded) renderHistory();
        if (omniCtrl && typeof omniCtrl.reloadTargetPlaylists === "function") {
          omniCtrl.reloadTargetPlaylists(selectPid || "");
        }
      } catch (err) {
        if (statusEl) setBanner(statusEl, err.message || "載入播放清單失敗", true);
      }
    }

    function ensureStudioContainers() {
      if (!plRoot || plBody) return;
      plRoot.replaceChildren();
      const top = el("div", "card-head");
      top.appendChild(el("h2", null, "我的播放清單"));
      const topActs = el("div", "actions");
      const discoverLink = el("a", "btn btn-sm btn-primary", "＋ 前往音樂與節目探索找歌");
      discoverLink.setAttribute("href", "#discover");
      const selBtn = Object.assign(el("button", selectModeActive ? "btn btn-sm btn-primary" : "btn btn-sm", selectModeActive ? "完成多選" : "多選操作"), { id: "select-mode-btn", type: "button" });
      selBtn.addEventListener("click", () => { selectModeActive = !selectModeActive; if (!selectModeActive) selectedIndices.clear(); renderStudioPlaylists(); });
      topActs.appendChild(discoverLink);
      topActs.appendChild(selBtn);
      top.appendChild(topActs);
      plBody = Object.assign(el("div"), { id: "studio-playlists-body" });
      plRoot.appendChild(top);
      plRoot.appendChild(plBody);
    }

    function renderStudioPlaylists() {
      if (!plRoot) return;
      ensureStudioContainers();
      plBody.replaceChildren();
      const selBtn = document.getElementById("select-mode-btn");
      if (selBtn) {
        selBtn.className = selectModeActive ? "btn btn-sm btn-primary" : "btn btn-sm";
        selBtn.textContent = selectModeActive ? "完成多選" : "多選操作";
      }

      const secTools = el("details", "studio-secondary-tools section-gap-sm");
      secTools.appendChild(el("summary", null, "手動建空白清單或匯入 M3U／多行網址"));
      const createForm = Object.assign(el("form", "media-inline-bar section-gap-sm"), { id: "pl-create-form" });
      const nameInp = Object.assign(el("input"), { id: "pl-create-name", type: "text", placeholder: "新播放清單名稱（例：晨間財經）", required: true });
      const aliasInp = Object.assign(el("input", "media-alias-inp"), { id: "pl-create-alias", type: "text", placeholder: "語音別名（選填）" });
      const addBtn = Object.assign(el("button", "btn btn-sm btn-primary", "+ 建立清單"), { type: "submit" });
      for (const n of [nameInp, aliasInp, addBtn]) createForm.appendChild(n);
      createForm.addEventListener("submit", (ev) => {
        ev.preventDefault();
        return runBusy(addBtn, "建立中…", async () => {
          const res = await apiJson("/api/portal/playlists", { method: "POST", body: JSON.stringify({ name: nameInp.value.trim(), alias: aliasInp.value.trim() }) });
          nameInp.value = ""; aliasInp.value = "";
          await reloadPlaylists(res.playlist && res.playlist.playlist_id);
        });
      });
      secTools.appendChild(createForm);

      const impForm = Object.assign(el("form", "media-inline-bar section-gap-sm"), { id: "pl-import-form" });
      const impInp = Object.assign(el("input"), { id: "pl-import-source", type: "text", placeholder: "匯入 YouTube 清單網址 / Mix RD... / 影片網址 / M3U", required: true });
      const impBtn = Object.assign(el("button", "btn btn-sm", "匯入曲目"), { id: "pl-import-btn", type: "submit" });
      impForm.appendChild(impInp); impForm.appendChild(impBtn);
      impForm.addEventListener("submit", (ev) => {
        ev.preventDefault();
        return runBusy(impBtn, "匯入中…", async () => {
          try {
            const url = activePlaylist ? `/api/portal/playlists/${encodeURIComponent(activePlaylist.playlist_id)}/import` : "/api/portal/media/import";
            const res = await apiJson(url, { method: "POST", body: JSON.stringify({ source: impInp.value.trim() }) });
            impInp.value = "";
            setBanner(statusEl, `已匯入 ${res.added_count ?? (res.tracks || []).length} 首曲目。`);
            await reloadPlaylists((res.playlist && res.playlist.playlist_id) || (activePlaylist && activePlaylist.playlist_id));
          } catch (err) {
            setBanner(statusEl, err.message || "匯入失敗", true);
          }
        });
      });
      secTools.appendChild(impForm);
      plBody.appendChild(secTools);

      const split = el("div", "studio-split section-gap-sm");
      const left = el("div", "playlist-list-panel");
      if (!playlists.length) left.appendChild(el("p", "muted", "尚無播放清單。"));
      for (const pl of playlists) {
        const isAct = activePlaylist && activePlaylist.playlist_id === pl.playlist_id;
        const btn = Object.assign(el("button", isAct ? "playlist-card-btn is-active" : "playlist-card-btn"), { type: "button" });
        btn.appendChild(el("span", null, `${pl.name}${pl.alias ? ` (${pl.alias})` : ""}`));
        btn.appendChild(el("span", "muted", `${pl.item_count || 0}`));
        btn.addEventListener("click", () => reloadPlaylists(pl.playlist_id));
        left.appendChild(btn);
      }

      const right = el("div");
      if (!activePlaylist) {
        right.appendChild(el("p", "muted", "選擇或建立一個播放清單檢視曲目。"));
      } else {
        const plTop = el("div", "actions section-gap-sm");
        const playAllBtn = setBtn(Object.assign(el("button", "btn btn-sm btn-primary"), { type: "button" }), "play", "在音箱播放整份清單");
        playAllBtn.addEventListener("click", () => speakerPlay({ playlist_id: activePlaylist.playlist_id, index: 0 }));
        const delPlBtn = Object.assign(el("button", "btn btn-sm btn-danger", "刪除清單"), { type: "button" });
        delPlBtn.addEventListener("click", async () => {
          if (!await confirmModal("刪除播放清單", `確定刪除「${activePlaylist.name}」？`)) return;
          await apiJson(`/api/portal/playlists/${encodeURIComponent(activePlaylist.playlist_id)}`, { method: "DELETE" });
          activePlaylist = null;
          await reloadPlaylists();
        });
        plTop.appendChild(playAllBtn); plTop.appendChild(delPlBtn);
        right.appendChild(plTop);

        const items = Array.isArray(activePlaylist.items) ? activePlaylist.items : [];
        if (selectedIndices.size > 0) {
          const bar = el("div", "batch-action-bar");
          bar.appendChild(el("strong", null, `已選 ${selectedIndices.size} 首`));
          const chosen = () => Array.from(selectedIndices).sort((a, b) => a - b).map((i) => items[i]).filter(Boolean);
          const nextBtn = Object.assign(el("button", "btn btn-sm", "下一首插播"), { type: "button" });
          nextBtn.addEventListener("click", async () => {
            const devid = getActiveDevid(); if (!devid) return;
            const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/queue`, { method: "POST", body: JSON.stringify({ action: "insert_next", tracks: chosen() }) });
            emitPlaybackUpdated(devid, res);
            setBanner(statusEl, "已將所選曲目插入下一首。");
          });
          const alarmBtn = Object.assign(el("button", "btn btn-sm", "設為鬧鐘鈴聲"), { type: "button" });
          alarmBtn.addEventListener("click", () => { const first = chosen()[0]; if (first) return setTrackAsAlarm(first); });
          const delSelBtn = Object.assign(el("button", "btn btn-sm btn-danger", "從清單移除"), { type: "button" });
          delSelBtn.addEventListener("click", async () => {
            const picks = chosen();
            if (!picks.length || !await confirmModal("從清單移除", `確定要移除已選取的 ${picks.length} 首曲目嗎？`)) return;
            for (const it of picks) {
              await apiJson(`/api/portal/playlists/${encodeURIComponent(activePlaylist.playlist_id)}/items/${encodeURIComponent(it.item_id)}`, { method: "DELETE" });
            }
            await reloadPlaylists(activePlaylist.playlist_id);
          });
          for (const b of [nextBtn, alarmBtn, delSelBtn]) bar.appendChild(b);
          right.appendChild(bar);
        }

        const wrap = el("div", "excel-sheet-wrap section-gap-sm");
        const table = el("table", "excel-sheet");
        const thead = document.createElement("thead");
        const htr = document.createElement("tr");
        for (const [cls, h] of [["", "選"], ["col-fold", "#"], ["", "標題"], ["col-fold", "頻道"], ["col-fold col-dur", "時間"], ["col-act", "操作"]]) htr.appendChild(el("th", cls || null, h));
        thead.appendChild(htr);
        const tbody = document.createElement("tbody");
        if (!items.length) {
          const etr = document.createElement("tr");
          const etd = el("td", "muted", "此清單尚無曲目。");
          etd.setAttribute("colspan", "6"); etr.appendChild(etd); tbody.appendChild(etr);
        }
        items.forEach((it, idx) => {
          const tr = el("tr", selectedIndices.has(idx) ? "track-row is-selected" : "track-row");
          const cb = Object.assign(el("input"), { type: "checkbox", checked: selectedIndices.has(idx) });
          cb.setAttribute("aria-label", `選取 ${it.title}`);
          cb.addEventListener("click", (ev) => {
            if (ev.shiftKey && lastAnchorIdx >= 0) {
              const lo = Math.min(lastAnchorIdx, idx), hi = Math.max(lastAnchorIdx, idx);
              for (let k = lo; k <= hi; k += 1) selectedIndices.add(k);
            } else {
              if (selectedIndices.has(idx)) selectedIndices.delete(idx); else selectedIndices.add(idx);
              lastAnchorIdx = idx;
            }
            renderStudioPlaylists();
          });
          const tdSel = document.createElement("td"); tdSel.appendChild(cb);
          tr.appendChild(tdSel);
          tr.appendChild(el("td", "col-fold", String(idx + 1)));
          const tdTitle = el("td");
          tdTitle.appendChild(el("span", null, it.title));
          if (it.cached_offline) tdTitle.appendChild(el("span", "badge badge-ok", "✓ 離線"));
          tdTitle.appendChild(el("div", "mobile-fold-sub muted", `#${idx + 1} · ${it.channel_title || "YouTube"} · ${fmtDur(it.duration_sec)}`));
          tr.appendChild(tdTitle);
          tr.appendChild(el("td", "muted col-fold", it.channel_title || ""));
          tr.appendChild(el("td", "muted col-fold col-dur", fmtDur(it.duration_sec)));
          const tdAct = el("td", "col-act");
          const acts = el("div", "actions");
          const pSpk = attachTip(setBtn(Object.assign(el("button", "btn btn-sm btn-primary btn-icon"), { type: "button" }), "play", ""), "音箱播放");
          pSpk.addEventListener("click", () => speakerPlay({ playlist_id: activePlaylist.playlist_id, index: idx }));
          const reorderUp = async () => {
            const ids = items.map((x) => x.item_id);
            [ids[idx - 1], ids[idx]] = [ids[idx], ids[idx - 1]];
            await apiJson(`/api/portal/playlists/${encodeURIComponent(activePlaylist.playlist_id)}/items/reorder`, { method: "POST", body: JSON.stringify({ ordered_item_ids: ids }) });
            await reloadPlaylists(activePlaylist.playlist_id);
          };
          const removeTrack = async () => {
            if (!await confirmModal("移除曲目", `確定要從「${activePlaylist.name}」移除「${it.title}」嗎？`)) return;
            await apiJson(`/api/portal/playlists/${encodeURIComponent(activePlaylist.playlist_id)}/items/${encodeURIComponent(it.item_id)}`, { method: "DELETE" });
            await reloadPlaylists(activePlaylist.playlist_id);
          };
          const api = ic();
          const more = api && typeof api.makeOverflowMenu === "function"
            ? api.makeOverflowMenu([
                { label: "瀏覽器試聽", onClick: () => previewInBrowser(it, items, idx) },
                { label: "上移", disabled: idx === 0, onClick: reorderUp },
                { label: "設為鬧鐘", onClick: () => setTrackAsAlarm(it) },
                { label: "移除曲目", className: "btn-danger", onClick: removeTrack },
              ])
            : Object.assign(el("button", "btn btn-sm btn-danger", "移除曲目"), { type: "button" });
          if (!api) more.addEventListener("click", removeTrack);
          acts.appendChild(pSpk); acts.appendChild(more);
          tdAct.appendChild(acts); tr.appendChild(tdAct);
          tbody.appendChild(tr);
        });
        table.appendChild(thead); table.appendChild(tbody); wrap.appendChild(table); right.appendChild(wrap);
      }
      split.appendChild(left); split.appendChild(right); plBody.appendChild(split);
    }

    let discoveryCtrl = null;
    function renderDiscovery() {
      if (!discRoot) return;
      if (typeof globalThis.initYtliteCuration === "function") {
        if (!discoveryCtrl) {
          discoveryCtrl = globalThis.initYtliteCuration({
            rootEl: discRoot,
            statusEl,
            apiJson,
            setBanner,
            withButtonBusy,
            getActiveDevid,
            onPlaylistMutated: (pid) => reloadPlaylists(pid),
            onSpeakerPlay: speakerPlay,
            onSetAlarm: setTrackAsAlarm,
          });
        } else if (typeof discoveryCtrl.reloadTargetPlaylists === "function") {
          discoveryCtrl.reloadTargetPlaylists(activePlaylist && activePlaylist.playlist_id);
        }
        return;
      }
      discRoot.replaceChildren();
      discRoot.appendChild(el("h2", null, "探索與搜尋"));
      const form = el("form", "media-inline-bar section-gap-sm");
      const qInp = Object.assign(el("input"), { id: "disc-search-query", type: "text", placeholder: "搜尋 YouTube 曲目（可全部連播或加入清單）", required: true });
      const btn = Object.assign(el("button", "btn btn-sm btn-primary", "搜尋"), { id: "disc-search-btn", type: "submit" });
      const playAll = setBtn(Object.assign(el("button", "btn btn-sm"), { type: "button", disabled: !discoveryTracks.length }), "play", "全部連播（動態佇列）");
      playAll.addEventListener("click", () => speakerPlay({ tracks: discoveryTracks, index: 0, playlist_title: `探索：${qInp.value || "搜尋結果"}` }));
      for (const n of [qInp, btn, playAll]) form.appendChild(n);
      const list = el("div", "section-gap-sm");
      form.addEventListener("submit", (ev) => {
        ev.preventDefault();
        return runBusy(btn, "搜尋中…", async () => {
          try {
            const res = await apiJson("/api/portal/media/search", { method: "POST", body: JSON.stringify({ query: qInp.value.trim(), limit: 10 }) });
            discoveryTracks = Array.isArray(res.results) ? res.results : [];
            renderDiscovery();
          } catch (err) {
            setBanner(statusEl, err.message || "搜尋曲目失敗", true);
          }
        });
      });
      discRoot.appendChild(form);
      for (let i = 0; i < discoveryTracks.length; i += 1) {
        const tr = discoveryTracks[i];
        const row = el("div", "queue-row");
        const head = el("div", "queue-row-head");
        head.appendChild(el("span", null, `${tr.title} · ${tr.author || ""}`));
        const acts = el("div", "actions");
        const pSpk = setBtn(Object.assign(el("button", "btn btn-sm btn-primary"), { type: "button" }), "play", "音箱");
        pSpk.addEventListener("click", () => speakerPlay({ tracks: discoveryTracks, index: i, playlist_title: "探索動態佇列" }));
        const pBrw = setBtn(Object.assign(el("button", "btn btn-sm"), { type: "button" }), "headphones", "試聽");
        pBrw.addEventListener("click", () => previewInBrowser(tr, discoveryTracks, i));
        const addBtn = Object.assign(el("button", "btn btn-sm", "＋ 加入清單"), { type: "button" });
        addBtn.addEventListener("click", async () => {
          if (!activePlaylist) { setBanner(statusEl, "請先建立並選取一個播放清單。", true); return; }
          await apiJson(`/api/portal/playlists/${encodeURIComponent(activePlaylist.playlist_id)}/items`, { method: "POST", body: JSON.stringify({ items: [tr] }) });
          await reloadPlaylists(activePlaylist.playlist_id);
        });
        for (const b of [pSpk, pBrw, addBtn]) acts.appendChild(b);
        head.appendChild(acts); row.appendChild(head); list.appendChild(row);
      }
      discRoot.appendChild(list);
    }

    function getHistoryExistingPid() {
      if (historyTargetPid && historyTargetPid !== HISTORY_NEW_SENTINEL && playlists.some((p) => p.playlist_id === historyTargetPid)) {
        return historyTargetPid;
      }
      if (historyTargetPid === HISTORY_NEW_SENTINEL) return "";
      if (activePlaylist && playlists.some((p) => p.playlist_id === activePlaylist.playlist_id)) {
        return activePlaylist.playlist_id;
      }
      return (playlists[0] && playlists[0].playlist_id) || "";
    }

    function historyItemToTrack(h) {
      const vid = String((h && h.video_id) || "").trim();
      return {
        video_id: vid,
        title: String((h && h.title) || vid).trim().slice(0, 240) || vid,
        author: String((h && (h.author || h.channel_title)) || "").trim().slice(0, 120),
        length_seconds: Math.max(0, Number((h && (h.length_seconds ?? h.duration_sec)) || 0) || 0),
      };
    }

    async function addHistoryTrackToPlaylist(h, triggerBtn, newInp) {
      const vid = String((h && h.video_id) || "").trim();
      if (!VALID_VID_RX.test(vid)) return;
      return runBusy(triggerBtn, "加入中…", async () => {
        try {
          const targetPid = getHistoryExistingPid();
          if (targetPid) {
            const targetPl = playlists.find((p) => p.playlist_id === targetPid);
            const targetName = (targetPl && targetPl.name) || "播放清單";
            const res = await apiJson(`/api/portal/playlists/${encodeURIComponent(targetPid)}/items`, {
              method: "POST",
              body: JSON.stringify({ items: [historyItemToTrack(h)] }),
            });
            const added = Number((res && res.added_count) || 0);
            const skipped = Number((res && res.skipped_duplicates) || 0);
            historyTargetPid = targetPid;
            if (added > 0) setBanner(statusEl, `已將「${h.title || vid}」加入「${targetName}」。`);
            else if (skipped > 0) setBanner(statusEl, `「${h.title || vid}」已在「${targetName}」中。`);
            else setBanner(statusEl, `已更新「${targetName}」。`);
            await reloadPlaylists(targetPid);
            return;
          }
          const cleanNew = String(historyNewPlDraft || "").trim();
          if (!cleanNew) {
            setBanner(statusEl, "請先輸入新播放清單名稱，或從下拉選單挑選既有清單。", true);
            if (newInp && typeof newInp.focus === "function") newInp.focus();
            return;
          }
          const res = await apiJson("/api/portal/playlists", {
            method: "POST",
            body: JSON.stringify({ name: cleanNew, items: [historyItemToTrack(h)] }),
          });
          const createdPid = (res && res.playlist && res.playlist.playlist_id) || "";
          const createdName = (res && res.playlist && res.playlist.name) || cleanNew;
          historyNewPlDraft = "";
          if (createdPid) historyTargetPid = createdPid;
          setBanner(statusEl, `已建立「${createdName}」並加入「${h.title || vid}」。`);
          await reloadPlaylists(createdPid);
        } catch (err) {
          setBanner(statusEl, (err && err.message) || "加入播放清單失敗", true);
        } finally {
          setBtn(triggerBtn, "plus", "加到播放清單");
        }
      });
    }

    function renderHistory() {
      if (!histRoot) return;
      histRoot.replaceChildren();
      const head = el("div", "card-head");
      head.appendChild(el("h2", null, "播放紀錄"));
      const refBtn = Object.assign(el("button", "btn btn-sm", "重新整理"), { type: "button" });
      refBtn.addEventListener("click", loadHistory);
      head.appendChild(refBtn);
      histRoot.appendChild(head);
      if (historyError) { histRoot.appendChild(el("p", "muted", "讀取播放紀錄失敗。")); return; }
      if (!historyItems.length) { histRoot.appendChild(el("p", "muted", "尚無播放紀錄。")); return; }

      const currentTargetPid = getHistoryExistingPid();
      const creatingNew = !currentTargetPid;
      const targetBar = el("div", "omni-target-bar section-gap-sm");
      const lbl = el("label", "omni-target-label", "加入目標：");
      lbl.setAttribute("for", "history-target-playlist");
      const sel = Object.assign(el("select"), { id: "history-target-playlist" });
      sel.setAttribute("aria-label", "播放紀錄目標播放清單");
      for (const p of playlists) {
        sel.appendChild(Object.assign(el("option", null, `${p.name}（${p.item_count || 0}）`), { value: p.playlist_id }));
      }
      sel.appendChild(Object.assign(el("option", null, "＋ 新建歌單…"), { value: HISTORY_NEW_SENTINEL }));
      sel.value = creatingNew ? HISTORY_NEW_SENTINEL : currentTargetPid;
      sel.addEventListener("change", () => {
        historyTargetPid = sel.value || HISTORY_NEW_SENTINEL;
        renderHistory();
      });
      targetBar.appendChild(lbl);
      targetBar.appendChild(sel);

      let newInp = null;
      if (creatingNew) {
        newInp = Object.assign(el("input", "omni-new-pl-input is-active"), {
          id: "history-new-pl-name",
          type: "text",
          value: historyNewPlDraft,
          placeholder: "輸入新播放清單名稱（必填）",
        });
        newInp.setAttribute("aria-label", "新播放清單名稱");
        newInp.addEventListener("input", () => { historyNewPlDraft = newInp.value; });
        const createBtn = setBtn(Object.assign(el("button", "btn btn-sm"), { id: "history-new-pl-btn", type: "button" }), "plus", "建立歌單");
        createBtn.addEventListener("click", () => runBusy(createBtn, "建立中…", async () => {
          try {
            const cleanName = String(historyNewPlDraft || "").trim();
            if (!cleanName) {
              setBanner(statusEl, "請先輸入新播放清單名稱，或從下拉選單挑選既有清單。", true);
              if (newInp && typeof newInp.focus === "function") newInp.focus();
              return;
            }
            const created = await apiJson("/api/portal/playlists", { method: "POST", body: JSON.stringify({ name: cleanName }) });
            const createdPid = (created && created.playlist && created.playlist.playlist_id) || "";
            const createdName = (created && created.playlist && created.playlist.name) || cleanName;
            historyNewPlDraft = "";
            if (createdPid) historyTargetPid = createdPid;
            setBanner(statusEl, `已建立播放清單「${createdName}」。`);
            await reloadPlaylists(createdPid);
          } catch (err) {
            setBanner(statusEl, (err && err.message) || "建立播放清單失敗", true);
          } finally {
            setBtn(createBtn, "plus", "建立歌單");
          }
        }));
        targetBar.appendChild(newInp);
        targetBar.appendChild(createBtn);
      }
      histRoot.appendChild(targetBar);

      for (const h of historyItems) {
        const row = el("div", "queue-row");
        const top = el("div", "queue-row-head");
        top.appendChild(el("span", "history-track-title", `${h.title}（${h.source || "speaker"} · ${h.played_at || ""}）`));
        const acts = el("div", "actions history-row-actions");
        const pBrw = setBtn(Object.assign(el("button", "btn btn-sm"), { type: "button" }), "headphones", "試聽");
        pBrw.addEventListener("click", () => previewInBrowser(h));
        const vid = String((h && h.video_id) || "").trim();
        const canAdd = VALID_VID_RX.test(vid);
        const addPlBtn = setBtn(Object.assign(el("button", "btn btn-sm btn-primary"), { type: "button", disabled: !canAdd }), "plus", "加到播放清單");
        addPlBtn.setAttribute("aria-label", canAdd ? `將 ${h.title || vid} 加到播放清單` : "此播放紀錄缺少有效影片 ID，無法加到播放清單");
        if (!canAdd) {
          const tip = "此播放紀錄缺少有效的 YouTube 影片 ID，無法加到播放清單";
          addPlBtn.title = tip;
          attachTip(addPlBtn, tip);
        } else {
          addPlBtn.addEventListener("click", () => addHistoryTrackToPlaylist(h, addPlBtn, newInp));
        }
        acts.appendChild(pBrw);
        acts.appendChild(addPlBtn);
        top.appendChild(acts);
        row.appendChild(top);
        histRoot.appendChild(row);
      }
    }

    async function loadHistory() {
      if (!histRoot) return;
      historyError = false;
      try {
        const res = await apiJson("/api/portal/media/history?limit=30");
        historyItems = Array.isArray(res.items) ? res.items : [];
      } catch {
        historyItems = [];
        historyError = true;
      }
      historyLoaded = true;
      renderHistory();
    }

    reloadPlaylists().then(() => {
      if (discoveryCtrl && typeof discoveryCtrl.reloadTargetPlaylists === "function") {
        discoveryCtrl.reloadTargetPlaylists(activePlaylist && activePlaylist.playlist_id);
      }
    });
    renderDiscovery();
    loadHistory();
    return { reloadPlaylists, onDeviceChange: () => {}, onPrefsLoaded: () => {} };
  };
})();
