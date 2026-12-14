/* Pure-DOM dual-mount YouTube omni-search & curation state controller (M3.1 split). */
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function setBtn(btn, iconName, textLabel) {
    const api = globalThis.BaoPortalIcons;
    if (api && typeof api.setIconButton === "function") return api.setIconButton(btn, iconName, textLabel, 16);
    btn.textContent = textLabel || "";
    return btn;
  }

  globalThis.initYtliteCuration = function initYtliteCuration(ctx) {
    const { rootEl, statusEl, apiJson, setBanner, withButtonBusy, getActiveDevid, onPlaylistMutated, onSpeakerPlay, onSetAlarm } = ctx;
    const pv = globalThis.BaoYtliteCurationPreview;
    if (!rootEl || !pv) return null;

    const compact = Boolean(ctx.compact);
    const NEW_SENTINEL = "__new__";
    const searchInputId = ctx.searchInputId || "disc-search-query";
    const searchBtnId = ctx.searchBtnId || "disc-search-btn";
    const targetSelectId = compact ? "studio-target-playlist" : "cur-target-playlist";
    const newNameInputId = compact ? "studio-new-pl-name" : "cur-new-pl-name";
    const newCreateBtnId = compact ? "studio-new-pl-btn" : "cur-new-pl-btn";
    const runBusy = typeof withButtonBusy === "function" ? withButtonBusy : async (_b, _l, fn) => fn();
    const banner = (msg, err = false) => (statusEl && typeof setBanner === "function" ? setBanner(statusEl, msg, err) : undefined);

    let playlists = [], targetPid = "", existingIds = new Set();
    let tracks = [], publicPlaylists = [], resolvedMeta = null;
    let searchQuery = "", searchPage = 1, hasMore = false, lastMode = "";
    let batchNameDraft = "", newPlNameDraft = "", expandedPlId = "", relatedExpanded = false;
    const selectedVids = new Set(), plSelected = new Map(), plCache = new Map();

    const getExistingTargetPid = () => (targetPid && targetPid !== NEW_SENTINEL && playlists.some((p) => p.playlist_id === targetPid) ? targetPid : "");
    const getTargetName = () => ((playlists.find((p) => p.playlist_id === getExistingTargetPid()) || {}).name) || "新歌單";
    const preview = pv.createBrowserPreviewPlayer({ compact, banner, onChange: () => render() });

    const bodyWrap = el("div", "omni-curation-body");
    let mountedContainers = false;
    function ensureRootContainers() {
      if (!mountedContainers) { rootEl.replaceChildren(preview.playerWrap, bodyWrap); mountedContainers = true; }
    }

    async function refreshTargetIds(pid) {
      if (!pid || pid === NEW_SENTINEL) { existingIds = new Set(); return; }
      try {
        const res = await apiJson(`/api/portal/playlists/${encodeURIComponent(pid)}`);
        const pl = (res && res.playlist) || {};
        const ids = Array.isArray(pl.existing_video_ids) ? pl.existing_video_ids : (Array.isArray(pl.items) ? pl.items.map((x) => x.video_id) : []);
        existingIds = new Set(ids.filter(Boolean));
      } catch { existingIds = new Set(); }
    }

    async function loadPlaylists(preferId) {
      try {
        const res = await apiJson("/api/portal/playlists");
        playlists = Array.isArray(res && res.playlists) ? res.playlists : [];
        if (preferId === NEW_SENTINEL) targetPid = NEW_SENTINEL;
        else if (preferId && playlists.some((p) => p.playlist_id === preferId)) targetPid = preferId;
        else if (targetPid !== NEW_SENTINEL && !playlists.some((p) => p.playlist_id === targetPid)) {
          targetPid = playlists[0] ? playlists[0].playlist_id : NEW_SENTINEL;
        }
        await refreshTargetIds(getExistingTargetPid());
        render();
      } catch { /* non-fatal initial load */ }
    }

    async function createPlaylistWithTracks(name, list, sourceUrl = "") {
      if (!list.length) return;
      const cleanName = String(name || "").trim();
      if (!cleanName) { banner("請先輸入新播放清單名稱，或從下拉選單挑選既有清單。", true); return; }
      const res = await apiJson("/api/portal/playlists", { method: "POST", body: JSON.stringify({ name: cleanName, source_url: sourceUrl, items: list }) });
      const createdPid = res && res.playlist ? res.playlist.playlist_id : "";
      for (const t of list) selectedVids.delete(String((t && t.video_id) || ""));
      banner(`已建立播放清單「${(res && res.playlist && res.playlist.name) || cleanName}」（共 ${list.length} 首）。`);
      await loadPlaylists(createdPid);
      if (typeof onPlaylistMutated === "function") await onPlaylistMutated(createdPid);
    }

    async function addTracksToTarget(list) {
      const existingPid = getExistingTargetPid();
      if (!existingPid) {
        const cleanNew = String(newPlNameDraft || "").trim();
        if (!cleanNew) { banner("請先輸入新播放清單名稱，或從下拉選單挑選既有清單。", true); return; }
        newPlNameDraft = "";
        return createPlaylistWithTracks(cleanNew, list);
      }
      if (!list.length) return;
      const res = await apiJson(`/api/portal/playlists/${encodeURIComponent(existingPid)}/items`, { method: "POST", body: JSON.stringify({ items: list }) });
      for (const t of list) {
        if (t && t.video_id) existingIds.add(String(t.video_id));
        selectedVids.delete(String((t && t.video_id) || ""));
      }
      if (Array.isArray(res && res.existing_video_ids)) existingIds = new Set(res.existing_video_ids);
      banner(`已加入「${getTargetName()}」（新增 ${Number((res && res.added_count) || list.length)} 首）。`);
      render();
      if (typeof onPlaylistMutated === "function") await onPlaylistMutated(existingPid);
    }

    async function importFullPlaylist(sourceUrl, fallbackTitle) {
      const existingPid = getExistingTargetPid();
      const cleanNew = String(newPlNameDraft || "").trim();
      const payload = existingPid
        ? { source: sourceUrl, playlist_id: existingPid }
        : { source: sourceUrl, ...(cleanNew ? { create_playlist_name: cleanNew } : {}) };
      const res = await apiJson("/api/portal/media/import", { method: "POST", body: JSON.stringify(payload) });
      const targetOutPid = (res && res.playlist && res.playlist.playlist_id) || existingPid || "";
      const finalName = (res && res.playlist && res.playlist.name) || (existingPid ? getTargetName() : (res && res.title)) || fallbackTitle || "匯入清單";
      const addedCnt = Number((res && res.added_count) ?? ((res && res.tracks && res.tracks.length) || 0));
      const skippedDups = Number((res && res.skipped_duplicates) || 0);
      if (existingPid) {
        const plItems = (res && res.playlist && Array.isArray(res.playlist.items)) ? res.playlist.items : [];
        for (const it of plItems) {
          if (it && it.video_id) existingIds.add(String(it.video_id));
        }
        banner(`已加入 ${addedCnt} 首至「${finalName}」（略過 ${skippedDups} 首重複）`);
      } else {
        newPlNameDraft = "";
        banner(`已匯入清單「${finalName}」（共 ${addedCnt} 首${skippedDups > 0 ? `，略過 ${skippedDups} 首重複` : ""}）。`);
      }
      await loadPlaylists(targetOutPid);
      if (typeof onPlaylistMutated === "function") await onPlaylistMutated(targetOutPid);
    }

    async function playOnSpeaker(tr, idx, list = tracks, title = "探索動態佇列") {
      if (typeof onSpeakerPlay === "function") return onSpeakerPlay({ tracks: list, index: idx, playlist_title: title });
      const dock = globalThis.BaoGlobalDock || globalThis.BaoStickyPlayer;
      const dockSel = document.getElementById("dock-dev-select");
      const devid = (typeof getActiveDevid === "function" && getActiveDevid()) || (dock && typeof dock.getActiveDevid === "function" && dock.getActiveDevid()) || (dockSel && dockSel.value) || "";
      if (!devid) { banner("請先選擇要投放的音箱。", true); return; }
      const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/play`, { method: "POST", body: JSON.stringify({ tracks: list, index: idx, playlist_title: title }) });
      const pb = res && res.playback;
      const bootId = (res && res.server_boot_id) || (pb && pb.server_boot_id) || "";
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof globalThis.CustomEvent === "function") {
        window.dispatchEvent(new globalThis.CustomEvent("bao:playback-updated", { detail: { devid, playback: pb, server_boot_id: bootId } }));
      } else if (globalThis.BaoGlobalDock && pb) {
        globalThis.BaoGlobalDock.renderSnapshot(pb, bootId);
      }
      banner(`已投放至音箱：${(res && res.track && res.track.title) || tr.title}`);
    }

    async function bindAlarm(tr) {
      if (typeof onSetAlarm === "function") return onSetAlarm(tr);
      const dock = globalThis.BaoGlobalDock || globalThis.BaoStickyPlayer;
      const dockSel = document.getElementById("dock-dev-select");
      const devid = (typeof getActiveDevid === "function" && getActiveDevid()) || (dock && typeof dock.getActiveDevid === "function" && dock.getActiveDevid()) || (dockSel && dockSel.value) || "";
      if (!devid) { banner("請先選擇要設定鬧鐘的音箱。", true); return; }
      await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/set-alarm`, { method: "POST", body: JSON.stringify({ video_id: tr.video_id, title: tr.title, time_hhmm: "07:30", label: String(tr.title || "").slice(0, 32) }) });
      banner(`已將「${tr.title}」設為 07:30 鬧鐘鈴聲。`);
    }

    async function doSearch(page) {
      const q = searchQuery.trim();
      if (!q) return;
      const existingPid = getExistingTargetPid();
      const qs = new URLSearchParams({ q, page: String(page), limit: "20", include_playlists: "1" });
      if (existingPid) qs.set("playlist_id", existingPid);
      const res = await apiJson(`/api/portal/ytlite/search?${qs.toString()}`);
      const next = Array.isArray(res && res.tracks) ? res.tracks : [];
      tracks = pv.dedupTracks(page > 1 ? tracks.concat(next) : next);
      if (page === 1) { publicPlaylists = pv.dedupPlaylists(Array.isArray(res && res.playlists) ? res.playlists : []); resolvedMeta = null; expandedPlId = ""; relatedExpanded = false; batchNameDraft = q; }
      lastMode = "search"; searchPage = Number((res && res.page) || page); hasMore = Boolean(res && res.has_more);
      for (const tr of next) if (tr.already_in_playlist && tr.video_id) existingIds.add(tr.video_id);
      render();
    }

    async function doResolve(url) {
      const clean = url.trim();
      if (!clean) return;
      const res = await apiJson("/api/portal/ytlite/resolve", { method: "POST", body: JSON.stringify({ url: clean, playlist_id: getExistingTargetPid() }) });
      lastMode = "resolve"; resolvedMeta = { kind: res.kind, source_id: res.source_id, title: res.title || res.source_id || clean, url: clean };
      tracks = pv.dedupTracks(Array.isArray(res && res.tracks) ? res.tracks : []);
      publicPlaylists = pv.dedupPlaylists(Array.isArray(res && res.playlists) ? res.playlists : []);
      expandedPlId = ""; relatedExpanded = false; hasMore = false; batchNameDraft = resolvedMeta.title; selectedVids.clear();
      for (const tr of tracks) if (tr.already_in_playlist && tr.video_id) existingIds.add(tr.video_id);
      render();
    }

    async function toggleExpandPlaylist(pl) {
      const pid = pl.playlist_id;
      if (expandedPlId === pid) { expandedPlId = ""; render(); return; }
      expandedPlId = pid;
      if (!plCache.has(pid)) {
        const qs = new URLSearchParams({ max_tracks: "30" });
        const existingPid = getExistingTargetPid();
        if (existingPid) qs.set("target_playlist_id", existingPid);
        plCache.set(pid, await apiJson(`/api/portal/ytlite/playlist/${encodeURIComponent(pid)}?${qs.toString()}`));
      }
      render();
    }

    const renderRow = (tr, idx, list, selSet) => pv.buildTrackRow({
      tr, idx, list, selSet, existingPid: getExistingTargetPid(), existingIds, targetName: getTargetName(),
      activePreviewId: preview.getActiveId(), runBusy, onAdd: addTracksToTarget,
      onPreview: (t) => preview.toggle(t), onPlaySpeaker: playOnSpeaker, onBindAlarm: bindAlarm, onRender: render,
    });

    function renderTargetBar() {
      const creatingNew = !getExistingTargetPid(), bar = el("div", "omni-target-bar section-gap-sm");
      const lbl = el("label", "omni-target-label", "加入目標："); lbl.setAttribute("for", targetSelectId);
      const sel = Object.assign(document.createElement("select"), { id: targetSelectId });
      sel.setAttribute("aria-label", "目標播放清單");
      for (const p of playlists) sel.appendChild(new Option(`${p.name}（${p.item_count || 0}）`, p.playlist_id));
      sel.appendChild(new Option("＋ 新建歌單…", NEW_SENTINEL));
      sel.value = creatingNew ? NEW_SENTINEL : targetPid;
      sel.addEventListener("change", async () => {
        targetPid = sel.value || NEW_SENTINEL;
        plCache.clear();
        for (const tr of tracks) tr.already_in_playlist = false;
        await refreshTargetIds(getExistingTargetPid());
        render();
      });
      const newInp = Object.assign(el("input", creatingNew ? "omni-new-pl-input is-active" : "omni-new-pl-input"), { id: newNameInputId, type: "text", value: newPlNameDraft, placeholder: creatingNew ? "輸入新播放清單名稱（必填）" : "新歌單名稱（例：希希歌單）" });
      newInp.setAttribute("aria-label", "新播放清單名稱");
      newInp.addEventListener("input", () => { newPlNameDraft = newInp.value; });
      const newBtn = setBtn(Object.assign(el("button", "btn btn-sm"), { id: newCreateBtnId, type: "button" }), "plus", "建立歌單");
      newBtn.addEventListener("click", () => runBusy(newBtn, "建立中…", async () => {
        const name = String(newInp.value || "").trim();
        if (!name) { banner("請先輸入新播放清單名稱，或從下拉選單挑選既有清單。", true); return; }
        const created = await apiJson("/api/portal/playlists", { method: "POST", body: JSON.stringify({ name }) });
        newPlNameDraft = ""; newInp.value = "";
        const pid = created && created.playlist ? created.playlist.playlist_id : "";
        await loadPlaylists(pid);
        if (typeof onPlaylistMutated === "function") await onPlaylistMutated(pid);
      }));
      for (const n of [lbl, sel, newInp, newBtn]) bar.appendChild(n);
      bodyWrap.appendChild(bar);
    }

    function render() {
      ensureRootContainers();
      bodyWrap.replaceChildren();
      if (!compact) bodyWrap.appendChild(el("h2", null, "探索與搜尋（YouTube 選曲加入歌單）"));
      renderTargetBar();

      const form = el("form", "omni-bar section-gap-sm");
      const qInp = Object.assign(el("input"), { id: searchInputId, type: "search", value: searchQuery, required: true, placeholder: "搜尋 YouTube 歌單／歌曲，或貼上影片、清單、頻道網址" });
      qInp.setAttribute("aria-label", "搜尋 YouTube 歌單、歌曲或貼上網址");
      const sBtn = setBtn(Object.assign(el("button", "btn btn-primary"), { id: searchBtnId, type: "submit" }), "search", "搜尋");
      form.addEventListener("submit", (ev) => {
        ev.preventDefault();
        return runBusy(sBtn, "載入中…", async () => {
          try { searchQuery = String(qInp.value || "").trim(); if (searchQuery) await (pv.looksLikeSource(searchQuery) ? doResolve(searchQuery) : doSearch(1)); }
          catch (err) { banner(err.message || "搜尋或解析失敗", true); }
        });
      });
      form.appendChild(qInp); form.appendChild(sBtn);
      if (tracks.length) {
        const playAll = setBtn(Object.assign(el("button", "btn btn-sm"), { type: "button" }), "play", "全部連播（音箱）");
        playAll.addEventListener("click", () => playOnSpeaker(tracks[0], 0, tracks));
        form.appendChild(playAll);
      }
      bodyWrap.appendChild(form);

      const existingPid = getExistingTargetPid(), tgtName = getTargetName();
      if (resolvedMeta) {
        const rc = el("div", "omni-pl-card"), rh = el("div", "omni-pl-head"), rm = el("div", "preview-track-meta"), ra = el("div", "actions");
        rm.appendChild(el("strong", null, resolvedMeta.title)); rm.appendChild(el("span", "muted", `${tracks.length} 首`));
        const impLbl = existingPid ? `一鍵匯入至「${tgtName}」` : `一鍵匯入「${resolvedMeta.title}」`;
        const impAll = Object.assign(el("button", "btn btn-sm btn-primary", impLbl), { type: "button" });
        impAll.addEventListener("click", () => runBusy(impAll, "匯入中…", async () => { try { await importFullPlaylist(resolvedMeta.url, resolvedMeta.title); } catch (err) { banner(err.message || "匯入失敗", true); } }));
        ra.appendChild(impAll); rh.appendChild(rm); rh.appendChild(ra); rc.appendChild(rh); bodyWrap.appendChild(rc);
      }

      if (publicPlaylists.length) {
        bodyWrap.appendChild(el("div", "omni-section-title", "精選公開播放清單"));
        for (const pl of publicPlaylists) {
          bodyWrap.appendChild(pv.buildPlaylistCard({
            pl, isExp: expandedPlId === pl.playlist_id, cachedDet: plCache.get(pl.playlist_id),
            existingPid, targetName: tgtName, selMap: plSelected, runBusy, banner,
            onToggleExpand: toggleExpandPlaylist, onImportAll: importFullPlaylist,
            onCreateWithTracks: createPlaylistWithTracks, onAddTracks: addTracksToTarget, renderSubRow: renderRow,
          }));
        }
      }

      if (selectedVids.size > 0) {
        const bBar = el("div", "batch-action-bar section-gap-sm");
        bBar.appendChild(el("strong", null, `已選 ${selectedVids.size} 首`));
        const nameInp = Object.assign(el("input", "omni-batch-name"), { type: "text", value: batchNameDraft, placeholder: "新播放清單名稱" });
        nameInp.setAttribute("aria-label", "以所選曲目建立的新清單名稱");
        nameInp.addEventListener("input", () => { batchNameDraft = nameInp.value; });
        const mkBtn = Object.assign(el("button", "btn btn-sm btn-primary", "以所選建立新清單"), { type: "button" });
        mkBtn.addEventListener("click", () => runBusy(mkBtn, "建立中…", async () => {
          const clean = String(nameInp.value || "").trim();
          if (!clean) { banner("請先輸入新播放清單名稱，或從下拉選單挑選既有清單。", true); return; }
          await createPlaylistWithTracks(clean, tracks.filter((t) => selectedVids.has(t.video_id)), resolvedMeta ? resolvedMeta.url : "");
        }));
        bBar.appendChild(nameInp); bBar.appendChild(mkBtn);
        if (existingPid) {
          const addSel = setBtn(Object.assign(el("button", "btn btn-sm"), { type: "button" }), "plus", `加入「${tgtName}」`);
          addSel.addEventListener("click", () => runBusy(addSel, "加入中…", () => addTracksToTarget(tracks.filter((t) => selectedVids.has(t.video_id)))));
          bBar.appendChild(addSel);
        }
        bodyWrap.appendChild(bBar);
      }

      const renderTracksSection = (hostNode) => {
        const list = el("div", "section-gap-sm");
        tracks.forEach((tr, idx) => list.appendChild(renderRow(tr, idx, tracks, selectedVids)));
        hostNode.appendChild(list);
        if (lastMode === "search" && hasMore) {
          const moreBtn = Object.assign(el("button", "btn btn-sm section-gap-sm", "載入更多"), { type: "button" });
          moreBtn.addEventListener("click", () => runBusy(moreBtn, "載入中…", () => doSearch(searchPage + 1)));
          hostNode.appendChild(moreBtn);
        }
      };

      if (tracks.length) {
        if (publicPlaylists.length) {
          const relHead = el("div", "omni-related-head section-gap-sm");
          const relToggle = Object.assign(el("button", "btn btn-sm omni-related-toggle", relatedExpanded ? `收合相關影片（${tracks.length} 部）` : `展開相關影片（${tracks.length} 部）`), { id: "cur-related-toggle", type: "button" });
          relToggle.setAttribute("aria-expanded", String(relatedExpanded));
          relToggle.setAttribute("aria-controls", "cur-related-body");
          relToggle.addEventListener("click", () => { relatedExpanded = !relatedExpanded; render(); });
          relHead.appendChild(relToggle);
          bodyWrap.appendChild(relHead);
          const relBody = Object.assign(el("div", relatedExpanded ? "omni-related-body" : "omni-related-body hidden"), { id: "cur-related-body", hidden: !relatedExpanded });
          renderTracksSection(relBody);
          bodyWrap.appendChild(relBody);
        } else {
          renderTracksSection(bodyWrap);
        }
      }
    }

    loadPlaylists();
    render();
    return {
      reloadTargetPlaylists: (preferId) => loadPlaylists(preferId),
      setTracks: (list) => { tracks = pv.dedupTracks(Array.isArray(list) ? list : []); render(); },
    };
  };
})();
