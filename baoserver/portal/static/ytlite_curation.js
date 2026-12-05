/* Pure-DOM dual-mount YouTube search, URL/channel browse & 1-click playlist curation shell (A4). */
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function fmtDur(sec) {
    const n = Math.max(0, Number(sec || 0) | 0);
    const m = Math.floor(n / 60);
    const s = String(n % 60).padStart(2, "0");
    return `${m}:${s}`;
  }

  globalThis.initYtliteCuration = function initYtliteCuration(ctx) {
    const { rootEl, statusEl, apiJson, setBanner, withButtonBusy, getActiveDevid, onPlaylistMutated, onSpeakerPlay, onSetAlarm } = ctx;
    if (!rootEl) return null;
    const runBusy = typeof withButtonBusy === "function" ? withButtonBusy : async (_b, _l, fn) => fn();
    const banner = (msg, err = false) => (statusEl && typeof setBanner === "function" ? setBanner(statusEl, msg, err) : undefined);

    let activeTab = "search";
    let playlists = [];
    let targetPid = "";
    let existingIds = new Set();
    let tracks = [];
    let channelPlaylists = [];
    let searchQuery = "";
    let searchPage = 1;
    let hasMore = false;
    let selectedVids = new Set();

    function getTargetPlaylist() {
      return playlists.find((p) => p.playlist_id === targetPid) || null;
    }

    function getTargetName() {
      const p = getTargetPlaylist();
      return (p && p.name) || "播放清單";
    }

    async function refreshTargetIds(pid) {
      if (!pid) { existingIds = new Set(); return; }
      try {
        const res = await apiJson(`/api/portal/playlists/${encodeURIComponent(pid)}`);
        const pl = (res && res.playlist) || {};
        const ids = Array.isArray(pl.existing_video_ids)
          ? pl.existing_video_ids
          : (Array.isArray(pl.items) ? pl.items.map((x) => x.video_id) : []);
        existingIds = new Set(ids.filter(Boolean));
      } catch {
        existingIds = new Set();
      }
    }

    async function loadPlaylists(preferId) {
      try {
        const res = await apiJson("/api/portal/playlists");
        playlists = Array.isArray(res && res.playlists) ? res.playlists : [];
        const picked = preferId && playlists.some((p) => p.playlist_id === preferId)
          ? preferId
          : (targetPid && playlists.some((p) => p.playlist_id === targetPid) ? targetPid : (playlists[0] ? playlists[0].playlist_id : ""));
        targetPid = picked;
        await refreshTargetIds(targetPid);
        render();
      } catch { /* non-fatal initial load */ }
    }

    async function addTracksToTarget(list) {
      if (!targetPid) {
        banner("請先建立或選擇目標播放清單。", true);
        return;
      }
      if (!list.length) return;
      const res = await apiJson(`/api/portal/playlists/${encodeURIComponent(targetPid)}/items`, {
        method: "POST",
        body: JSON.stringify({ items: list }),
      });
      for (const t of list) {
        if (t && t.video_id) existingIds.add(String(t.video_id));
        selectedVids.delete(String(t.video_id || ""));
      }
      if (Array.isArray(res && res.existing_video_ids)) {
        existingIds = new Set(res.existing_video_ids);
      }
      banner(`已加入「${getTargetName()}」（新增 ${Number((res && res.added_count) || list.length)} 首）。`);
      render();
      if (typeof onPlaylistMutated === "function") await onPlaylistMutated(targetPid);
    }

    function previewTrack(tr, idx) {
      if (globalThis.BaoStickyPlayer && typeof globalThis.BaoStickyPlayer.playBrowserTrack === "function") {
        globalThis.BaoStickyPlayer.playBrowserTrack(tr, tracks, idx);
      }
    }

    async function playOnSpeaker(tr, idx) {
      if (typeof onSpeakerPlay === "function") {
        return onSpeakerPlay({ tracks, index: idx, playlist_title: "探索動態佇列" });
      }
      const devid = typeof getActiveDevid === "function" ? getActiveDevid() : "";
      if (!devid) { banner("請先選擇要投放的音箱。", true); return; }
      const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/play`, {
        method: "POST",
        body: JSON.stringify({ tracks, index: idx, playlist_title: "探索動態佇列" }),
      });
      banner(`已投放至音箱：${(res && res.track && res.track.title) || tr.title}`);
    }

    async function bindAlarm(tr) {
      if (typeof onSetAlarm === "function") return onSetAlarm(tr);
      const devid = typeof getActiveDevid === "function" ? getActiveDevid() : "";
      if (!devid) { banner("請先選擇要設定鬧鐘的音箱。", true); return; }
      await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/set-alarm`, {
        method: "POST",
        body: JSON.stringify({ video_id: tr.video_id, title: tr.title, time_hhmm: "07:30", label: String(tr.title || "").slice(0, 32) }),
      });
      banner(`已將「${tr.title}」設為 07:30 鬧鐘鈴聲。`);
    }

    async function doSearch(page) {
      const q = searchQuery.trim();
      if (!q) return;
      const qs = new URLSearchParams({ q, page: String(page), limit: "20" });
      if (targetPid) qs.set("playlist_id", targetPid);
      const res = await apiJson(`/api/portal/ytlite/search?${qs.toString()}`);
      const next = Array.isArray(res && res.tracks) ? res.tracks : [];
      tracks = page > 1 ? tracks.concat(next) : next;
      searchPage = Number((res && res.page) || page);
      hasMore = Boolean(res && res.has_more);
      channelPlaylists = [];
      for (const tr of next) if (tr.already_in_playlist && tr.video_id) existingIds.add(tr.video_id);
      render();
    }

    async function doResolve(url) {
      const res = await apiJson("/api/portal/ytlite/resolve", {
        method: "POST",
        body: JSON.stringify({ url: url.trim(), playlist_id: targetPid }),
      });
      tracks = Array.isArray(res && res.tracks) ? res.tracks : [];
      channelPlaylists = Array.isArray(res && res.playlists) ? res.playlists : [];
      hasMore = false;
      for (const tr of tracks) if (tr.already_in_playlist && tr.video_id) existingIds.add(tr.video_id);
      render();
    }

    async function doChannel(cid) {
      const qs = targetPid ? `?playlist_id=${encodeURIComponent(targetPid)}` : "";
      const res = await apiJson(`/api/portal/ytlite/channel/${encodeURIComponent(cid.trim())}${qs}`);
      tracks = Array.isArray(res && res.tracks) ? res.tracks : [];
      channelPlaylists = Array.isArray(res && res.playlists) ? res.playlists : [];
      hasMore = false;
      for (const tr of tracks) if (tr.already_in_playlist && tr.video_id) existingIds.add(tr.video_id);
      render();
    }

    async function doPlaylistLoad(pid) {
      const qs = targetPid ? `?target_playlist_id=${encodeURIComponent(targetPid)}` : "";
      const res = await apiJson(`/api/portal/ytlite/playlist/${encodeURIComponent(pid)}${qs}`);
      tracks = Array.isArray(res && res.tracks) ? res.tracks : [];
      hasMore = false;
      for (const tr of tracks) if (tr.already_in_playlist && tr.video_id) existingIds.add(tr.video_id);
      render();
    }

    function render() {
      rootEl.replaceChildren();
      rootEl.appendChild(el("h2", null, "探索與搜尋（YouTube 選曲加入歌單）"));

      const bar = el("div", "preview-batch-bar section-gap-sm");
      bar.appendChild(el("strong", null, "目標歌單："));
      const sel = Object.assign(document.createElement("select"), { id: "cur-target-playlist" });
      sel.setAttribute("aria-label", "目標播放清單");
      if (!playlists.length) sel.appendChild(new Option("尚未建立播放清單", ""));
      for (const p of playlists) sel.appendChild(new Option(`${p.name}（${p.item_count || 0}）`, p.playlist_id));
      if (targetPid) sel.value = targetPid;
      sel.addEventListener("change", async () => {
        targetPid = sel.value;
        await refreshTargetIds(targetPid);
        render();
      });
      const newInp = Object.assign(el("input"), { id: "cur-new-pl-name", type: "text", placeholder: "新歌單名稱（例：希希歌單）" });
      const newBtn = Object.assign(el("button", "btn btn-sm", "＋ 快速建單"), { id: "cur-new-pl-btn", type: "button" });
      newBtn.addEventListener("click", () => runBusy(newBtn, "建立中…", async () => {
        const name = (newInp.value || "").trim();
        if (!name) return;
        const created = await apiJson("/api/portal/playlists", { method: "POST", body: JSON.stringify({ name }) });
        newInp.value = "";
        const pid = created && created.playlist ? created.playlist.playlist_id : "";
        await loadPlaylists(pid);
        if (typeof onPlaylistMutated === "function") await onPlaylistMutated(pid);
      }));
      for (const n of [sel, newInp, newBtn]) bar.appendChild(n);
      rootEl.appendChild(bar);

      const tabs = el("div", "reveal-tabs");
      for (const [key, label] of [["search", "關鍵字搜尋"], ["url", "貼上網址／清單"], ["channel", "頻道瀏覽"]]) {
        const b = Object.assign(el("button", activeTab === key ? "reveal-tab-btn active" : "reveal-tab-btn", label), { type: "button" });
        b.addEventListener("click", () => { activeTab = key; render(); });
        tabs.appendChild(b);
      }
      rootEl.appendChild(tabs);

      if (activeTab === "search") {
        const form = el("form", "media-inline-bar section-gap-sm");
        const qInp = Object.assign(el("input"), { id: "disc-search-query", type: "text", value: searchQuery, placeholder: "搜尋 YouTube 曲目（可一鍵加入歌單）", required: true });
        const sBtn = Object.assign(el("button", "btn btn-sm btn-primary", "搜尋"), { id: "disc-search-btn", type: "submit" });
        const playAll = Object.assign(el("button", "btn btn-sm", "▶ 全部連播（動態佇列）"), { type: "button", disabled: !tracks.length });
        playAll.addEventListener("click", () => tracks.length && playOnSpeaker(tracks[0], 0));
        form.addEventListener("submit", (ev) => {
          ev.preventDefault();
          searchQuery = qInp.value || "";
          return runBusy(sBtn, "搜尋中…", async () => {
            try { await doSearch(1); } catch (err) { banner(err.message || "搜尋失敗", true); }
          });
        });
        for (const n of [qInp, sBtn, playAll]) form.appendChild(n);
        rootEl.appendChild(form);
      } else if (activeTab === "url") {
        const form = el("form", "media-inline-bar section-gap-sm");
        const uInp = Object.assign(el("input"), { id: "cur-resolve-url", type: "text", placeholder: "貼上 YouTube 影片、播放清單 (list=...) 或頻道網址", required: true });
        const uBtn = Object.assign(el("button", "btn btn-sm btn-primary", "解析載入"), { id: "cur-resolve-btn", type: "submit" });
        form.addEventListener("submit", (ev) => {
          ev.preventDefault();
          return runBusy(uBtn, "解析中…", async () => {
            try { await doResolve(uInp.value || ""); } catch (err) { banner(err.message || "解析失敗", true); }
          });
        });
        form.appendChild(uInp); form.appendChild(uBtn); rootEl.appendChild(form);
      } else {
        const form = el("form", "media-inline-bar section-gap-sm");
        const cInp = Object.assign(el("input"), { id: "cur-channel-id", type: "text", placeholder: "輸入頻道 @Handle 或 UC... ID", required: true });
        const cBtn = Object.assign(el("button", "btn btn-sm btn-primary", "瀏覽頻道"), { id: "cur-channel-btn", type: "submit" });
        form.addEventListener("submit", (ev) => {
          ev.preventDefault();
          return runBusy(cBtn, "載入中…", async () => {
            try { await doChannel(cInp.value || ""); } catch (err) { banner(err.message || "載入頻道失敗", true); }
          });
        });
        form.appendChild(cInp); form.appendChild(cBtn); rootEl.appendChild(form);
      }

      if (channelPlaylists.length) {
        const chBar = el("div", "pill-row section-gap-sm");
        for (const cp of channelPlaylists) {
          const cb = Object.assign(el("button", "btn btn-sm", `📂 ${cp.title}`), { type: "button" });
          cb.addEventListener("click", () => doPlaylistLoad(cp.playlist_id));
          chBar.appendChild(cb);
        }
        rootEl.appendChild(chBar);
      }

      if (selectedVids.size > 0) {
        const bBar = el("div", "batch-action-bar section-gap-sm");
        bBar.appendChild(el("strong", null, `已選 ${selectedVids.size} 首`));
        const batchBtn = Object.assign(el("button", "btn btn-sm btn-primary", `批次加入「${getTargetName()}」`), { type: "button" });
        batchBtn.addEventListener("click", () => runBusy(batchBtn, "加入中…", () => addTracksToTarget(tracks.filter((t) => selectedVids.has(t.video_id)))));
        bBar.appendChild(batchBtn);
        rootEl.appendChild(bBar);
      }

      const list = el("div", "section-gap-sm");
      tracks.forEach((tr, idx) => {
        const inTarget = Boolean(tr.already_in_playlist || existingIds.has(tr.video_id));
        const row = el("div", "preview-track-row");
        const meta = el("div", "preview-track-meta");
        const cb = Object.assign(el("input"), { type: "checkbox", checked: selectedVids.has(tr.video_id) });
        cb.addEventListener("change", () => {
          if (cb.checked) selectedVids.add(tr.video_id);
          else selectedVids.delete(tr.video_id);
          render();
        });
        meta.appendChild(cb);
        meta.appendChild(el("span", null, `${tr.title} · ${tr.author || "YouTube"}（${fmtDur(tr.length_seconds)}）`));
        if (inTarget) meta.appendChild(el("span", "badge badge-ok", "已加入 ✓"));

        const acts = el("div", "actions");
        const addBtn = Object.assign(el("button", "btn btn-sm btn-primary", `＋ 加入「${getTargetName()}」`), { type: "button" });
        addBtn.addEventListener("click", () => runBusy(addBtn, "加入中…", () => addTracksToTarget([tr])));
        const brwBtn = Object.assign(el("button", "btn btn-sm", "🎧 試聽"), { type: "button" });
        brwBtn.addEventListener("click", () => previewTrack(tr, idx));
        const spkBtn = Object.assign(el("button", "btn btn-sm", "投放"), { type: "button" });
        spkBtn.addEventListener("click", () => playOnSpeaker(tr, idx));
        const almBtn = Object.assign(el("button", "btn btn-sm", "設為鬧鐘"), { type: "button" });
        almBtn.addEventListener("click", () => bindAlarm(tr));
        for (const b of [addBtn, brwBtn, spkBtn, almBtn]) acts.appendChild(b);
        row.appendChild(meta); row.appendChild(acts); list.appendChild(row);
      });
      rootEl.appendChild(list);

      if (activeTab === "search" && hasMore) {
        const moreBtn = Object.assign(el("button", "btn btn-sm section-gap-sm", "載入更多"), { type: "button" });
        moreBtn.addEventListener("click", () => runBusy(moreBtn, "載入中…", () => doSearch(searchPage + 1)));
        rootEl.appendChild(moreBtn);
      }
    }

    loadPlaylists();
    render();
    return {
      reloadTargetPlaylists: (preferId) => loadPlaylists(preferId),
      setTracks: (list) => { tracks = Array.isArray(list) ? list : []; render(); },
    };
  };
})();
