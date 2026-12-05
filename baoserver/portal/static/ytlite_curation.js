/* Pure-DOM dual-mount YouTube unified omni-search, public playlist expand/import & curation (A4). */
(function () {
  const NS_SVG = "http://www.w3.org/2000/svg";

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function svgIcon(d) {
    if (typeof document.createElementNS !== "function") return el("span", null, "⋯");
    const svg = document.createElementNS(NS_SVG, "svg");
    for (const [k, v] of [["viewBox", "0 0 24 24"], ["width", "18"], ["height", "18"], ["fill", "none"], ["stroke", "currentColor"], ["stroke-width", "2"], ["stroke-linecap", "round"], ["stroke-linejoin", "round"], ["aria-hidden", "true"]]) svg.setAttribute(k, v);
    const p = document.createElementNS(NS_SVG, "path");
    p.setAttribute("d", d);
    svg.appendChild(p);
    return svg;
  }

  const _NOISE_ATOM = "(?:official(?:\\s+(?:music\\s+)?(?:video|m/?v|mv|audio|lyric(?:s)?(?:\\s+video)?|visualizer|channel))?|music\\s+video|lyric(?:s)?(?:\\s*(?:video|mv))?|m/?v|mv|audio|visualizer|live(?:\\s*(?:版|version|ver\\.?))?|純享版?|完整版|歌詞版?|動態歌詞|拼音歌詞|字幕版?|中字(?:幕)?|高音質|無損(?:音質)?|乾淨無廣告版?|無廣告版?|hd|hq|4k|uhd|1080p|720p|full\\s*(?:ver\\.?|version)|pure(?:\\s*version)?|topic)";
  const _NOISE_FULL_RX = new RegExp(`^${_NOISE_ATOM}(?:[\\s/|·•\\-–—_,+]+${_NOISE_ATOM})*$`);
  const _BRACKET_RX = /([(\[【〔])([^)\]}】〕]{1,80})([)\]}】〕])/g;
  const _TRAILING_TITLE_RX = new RegExp(`(?:\\s*[\\-–—|·•/]+\\s*|\\s+)${_NOISE_ATOM}\\s*$`);
  const _TRAILING_AUTHOR_RX = /(?:\s*[\-–—|·•/]+\s*topic|\s+official(?:\s+channel)?)\s*$/;
  function canonicalText(raw, isAuthor = false) {
    const base = String(raw || "").normalize("NFKC").trim().toLowerCase().replace(/\s+/g, " ");
    if (!base) return "";
    let cur = isAuthor ? base.replace(_TRAILING_AUTHOR_RX, "").trim() : base;
    if (!isAuthor) {
      for (let i = 0; i < 4; i += 1) {
        const nxt = cur.replace(_BRACKET_RX, (m, _l, s) => (_NOISE_FULL_RX.test(s.trim()) ? " " : m)).replace(_TRAILING_TITLE_RX, "").trim();
        if (nxt === cur) break;
        cur = nxt;
      }
    }
    return cur.replace(/[\p{P}\p{S}]+/gu, " ").replace(/\s+/g, " ").trim() || base;
  }
  function dedupTracks(list) {
    const kept = [], seenVids = new Set(), seenTA = new Set(), seenNoMeta = new Set(), dursByTitle = new Map();
    for (const tr of list || []) {
      const vid = String((tr && tr.video_id) || "").trim();
      if (vid && seenVids.has(vid)) continue;
      const ct = canonicalText(tr && tr.title, false), ca = canonicalText(tr && tr.author, true);
      const dur = Math.max(0, Number((tr && tr.length_seconds) || 0) | 0);
      if (ct && ((ca && seenTA.has(`${ct}\0${ca}`)) || (!ca && dur === 0 && seenNoMeta.has(ct)) || (dur > 0 && (dursByTitle.get(ct) || []).some((pd) => Math.abs(dur - pd) <= 5)))) continue;
      kept.push(tr);
      if (vid) seenVids.add(vid);
      if (ct) {
        if (ca) seenTA.add(`${ct}\0${ca}`);
        else if (dur === 0) seenNoMeta.add(ct);
        if (dur > 0) { const arr = dursByTitle.get(ct) || []; arr.push(dur); dursByTitle.set(ct, arr); }
      }
    }
    return kept;
  }
  function dedupPlaylists(list) {
    const kept = [], seenPids = new Set(), seenKeys = new Set();
    for (const pl of list || []) {
      const pid = String((pl && pl.playlist_id) || "").trim();
      if (pid && seenPids.has(pid)) continue;
      const ct = canonicalText(pl && pl.title, false), ca = canonicalText(pl && pl.author, true);
      if (ct && seenKeys.has(`${ct}\0${ca}`)) continue;
      kept.push(pl);
      if (pid) seenPids.add(pid);
      if (ct) seenKeys.add(`${ct}\0${ca}`);
    }
    return kept;
  }

  function fmtDur(sec) {
    const n = Math.max(0, Number(sec || 0) | 0);
    return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;
  }

  function looksLikeSource(raw) {
    const s = String(raw || "").trim();
    if (!s) return false;
    if (/^https?:\/\//i.test(s) || /^www\./i.test(s) || /youtu\.be\//i.test(s) || /youtube\.com\//i.test(s)) return true;
    return /^(UC[A-Za-z0-9_-]{22}|(?:PL|RD|UU|LL|OL)[A-Za-z0-9_-]{8,}|@[A-Za-z0-9_.-]{2,}|[A-Za-z0-9_-]{11})$/.test(s);
  }

  let _overflowHooked = false;
  function ensureOverflowCloser() {
    if (_overflowHooked || typeof document === "undefined" || typeof document.addEventListener !== "function") return;
    _overflowHooked = true;
    document.addEventListener("click", (ev) => {
      if (typeof document.querySelectorAll !== "function") return;
      document.querySelectorAll("details.action-overflow[open]").forEach((d) => {
        if (!ev.target || (typeof d.contains === "function" && !d.contains(ev.target))) d.open = false;
      });
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && typeof document.querySelectorAll === "function") {
        document.querySelectorAll("details.action-overflow[open]").forEach((d) => { d.open = false; });
      }
    });
  }

  globalThis.initYtliteCuration = function initYtliteCuration(ctx) {
    const { rootEl, statusEl, apiJson, setBanner, withButtonBusy, getActiveDevid, onPlaylistMutated, onSpeakerPlay, onSetAlarm } = ctx;
    if (!rootEl) return null;
    ensureOverflowCloser();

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
    let batchNameDraft = "", newPlNameDraft = "";
    let previewVideoId = "", previewTrackMeta = null;
    const selectedVids = new Set();
    const plSelected = new Map();
    const plCache = new Map();
    let expandedPlId = "";

    const getExistingTargetPid = () => (targetPid && targetPid !== NEW_SENTINEL && playlists.some((p) => p.playlist_id === targetPid) ? targetPid : "");
    const getTargetPlaylist = () => playlists.find((p) => p.playlist_id === getExistingTargetPid()) || null;
    const getTargetName = () => (getTargetPlaylist() && getTargetPlaylist().name) || "新歌單";

    const playerWrap = Object.assign(el("div", "omni-browser-player"), { hidden: true });
    const playerMeta = el("div", "omni-browser-player-meta"), playerTitleEl = el("div", "omni-preview-title"), playerStateEl = el("span", "muted omni-preview-state");
    playerMeta.appendChild(playerTitleEl); playerMeta.appendChild(playerStateEl);
    const playerCtrl = el("div", "omni-browser-player-ctrl");
    const audioEl = Object.assign(el("audio"), { controls: true, preload: "metadata" });
    audioEl.setAttribute("aria-label", "網頁試聽音訊播放器");
    const stopPreviewBtn = Object.assign(el("button", "btn btn-sm", "⏹ 停止"), { type: "button", id: `${compact ? "studio" : "cur"}-preview-stop` });
    stopPreviewBtn.setAttribute("aria-label", "停止網頁試聽");
    stopPreviewBtn.addEventListener("click", () => stopPreview());
    playerCtrl.appendChild(audioEl);
    playerCtrl.appendChild(stopPreviewBtn);
    playerWrap.appendChild(playerMeta);
    playerWrap.appendChild(playerCtrl);

    audioEl.addEventListener("playing", () => { if (previewVideoId) playerStateEl.textContent = "正在網頁試聽（不投放音箱）"; });
    audioEl.addEventListener("pause", () => { if (previewVideoId && !audioEl.ended) playerStateEl.textContent = "已暫停"; });
    audioEl.addEventListener("ended", () => stopPreview());
    audioEl.addEventListener("error", () => {
      if (!previewVideoId) return;
      playerStateEl.textContent = "網頁試聽音訊載入失敗";
      banner("網頁試聽音訊載入失敗，請稍後再試。", true);
    });

    const bodyWrap = el("div", "omni-curation-body");
    let mountedContainers = false;
    function ensureRootContainers() {
      if (!mountedContainers) {
        rootEl.replaceChildren(playerWrap, bodyWrap);
        mountedContainers = true;
      }
    }

    async function refreshTargetIds(pid) {
      if (!pid || pid === NEW_SENTINEL) { existingIds = new Set(); return; }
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
        if (preferId === NEW_SENTINEL) {
          targetPid = NEW_SENTINEL;
        } else if (preferId && playlists.some((p) => p.playlist_id === preferId)) {
          targetPid = preferId;
        } else if (targetPid === NEW_SENTINEL) {
          targetPid = NEW_SENTINEL;
        } else if (targetPid && playlists.some((p) => p.playlist_id === targetPid)) {
          // keep selected target playlist
        } else {
          targetPid = playlists[0] ? playlists[0].playlist_id : NEW_SENTINEL;
        }
        await refreshTargetIds(getExistingTargetPid());
        render();
      } catch { /* non-fatal initial load */ }
    }

    async function addTracksToTarget(list) {
      const existingPid = getExistingTargetPid();
      if (!existingPid) {
        const cleanNew = String(newPlNameDraft || "").trim();
        if (!cleanNew) {
          banner("請先輸入新播放清單名稱，或從下拉選單挑選既有清單。", true);
          const inp = document.getElementById(newNameInputId);
          if (inp && typeof inp.focus === "function") inp.focus();
          return;
        }
        newPlNameDraft = "";
        return createPlaylistWithTracks(cleanNew, list);
      }
      if (!list.length) return;
      const res = await apiJson(`/api/portal/playlists/${encodeURIComponent(existingPid)}/items`, {
        method: "POST", body: JSON.stringify({ items: list }),
      });
      for (const t of list) {
        if (t && t.video_id) existingIds.add(String(t.video_id));
        selectedVids.delete(String((t && t.video_id) || ""));
      }
      if (Array.isArray(res && res.existing_video_ids)) existingIds = new Set(res.existing_video_ids);
      banner(`已加入「${getTargetName()}」（新增 ${Number((res && res.added_count) || list.length)} 首）。`);
      render();
      if (typeof onPlaylistMutated === "function") await onPlaylistMutated(existingPid);
    }

    async function createPlaylistWithTracks(name, list, sourceUrl = "") {
      if (!list.length) return;
      const cleanName = String(name || "").trim();
      if (!cleanName) {
        banner("請先輸入新播放清單名稱，或從下拉選單挑選既有清單。", true);
        const inp = document.getElementById(newNameInputId);
        if (inp && typeof inp.focus === "function") inp.focus();
        return;
      }
      const res = await apiJson("/api/portal/playlists", {
        method: "POST", body: JSON.stringify({ name: cleanName, source_url: sourceUrl, items: list }),
      });
      const createdPid = res && res.playlist ? res.playlist.playlist_id : "";
      for (const t of list) selectedVids.delete(String((t && t.video_id) || ""));
      banner(`已建立播放清單「${(res && res.playlist && res.playlist.name) || cleanName}」（共 ${list.length} 首）。`);
      await loadPlaylists(createdPid);
      if (typeof onPlaylistMutated === "function") await onPlaylistMutated(createdPid);
    }

    async function importFullPlaylist(sourceUrl, fallbackTitle) {
      const res = await apiJson("/api/portal/media/import", {
        method: "POST", body: JSON.stringify({ source: sourceUrl }),
      });
      const createdPid = (res && res.playlist && res.playlist.playlist_id) || "";
      const finalName = (res && res.playlist && res.playlist.name) || res.title || fallbackTitle || "匯入清單";
      const cnt = Number((res && res.added_count) ?? ((res && res.tracks && res.tracks.length) || 0));
      banner(`已匯入清單「${finalName}」（共 ${cnt} 首）。`);
      await loadPlaylists(createdPid);
      if (typeof onPlaylistMutated === "function") await onPlaylistMutated(createdPid);
    }

    function stopPreview() {
      previewVideoId = "";
      previewTrackMeta = null;
      if (typeof audioEl.pause === "function") audioEl.pause();
      if (typeof audioEl.removeAttribute === "function") audioEl.removeAttribute("src");
      else audioEl.src = "";
      playerWrap.hidden = true;
      render();
    }

    function previewTrack(tr) {
      const vid = String((tr && tr.video_id) || "").trim();
      if (!vid) return;
      if (previewVideoId === vid) { stopPreview(); return; }
      previewVideoId = vid;
      previewTrackMeta = tr;
      playerTitleEl.textContent = `🎧 網頁試聽：${String(tr.title || vid)}${tr.author ? ` · ${tr.author}` : ""}`;
      playerStateEl.textContent = "載入音訊中…";
      playerWrap.hidden = false;
      audioEl.src = `/api/portal/ytlite/preview/${encodeURIComponent(vid)}`;
      if (typeof audioEl.load === "function") audioEl.load();
      if (typeof audioEl.play === "function") {
        Promise.resolve(audioEl.play()).catch(() => {
          if (previewVideoId === vid) playerStateEl.textContent = "點擊下方播放器開始試聽";
        });
      }
      render();
    }

    async function playOnSpeaker(tr, idx, list = tracks, title = "探索動態佇列") {
      if (typeof onSpeakerPlay === "function") return onSpeakerPlay({ tracks: list, index: idx, playlist_title: title });
      const devid = typeof getActiveDevid === "function" ? getActiveDevid() : "";
      if (!devid) { banner("請先選擇要投放的音箱。", true); return; }
      const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/play`, {
        method: "POST", body: JSON.stringify({ tracks: list, index: idx, playlist_title: title }),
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
      const existingPid = getExistingTargetPid();
      const qs = new URLSearchParams({ q, page: String(page), limit: "20", include_playlists: "1" });
      if (existingPid) qs.set("playlist_id", existingPid);
      const res = await apiJson(`/api/portal/ytlite/search?${qs.toString()}`);
      const next = Array.isArray(res && res.tracks) ? res.tracks : [];
      tracks = dedupTracks(page > 1 ? tracks.concat(next) : next);
      if (page === 1) {
        publicPlaylists = dedupPlaylists(Array.isArray(res && res.playlists) ? res.playlists : []);
        resolvedMeta = null;
        expandedPlId = "";
        batchNameDraft = q;
      }
      lastMode = "search";
      searchPage = Number((res && res.page) || page);
      hasMore = Boolean(res && res.has_more);
      for (const tr of next) if (tr.already_in_playlist && tr.video_id) existingIds.add(tr.video_id);
      render();
    }

    async function doResolve(url) {
      const clean = url.trim();
      if (!clean) return;
      const existingPid = getExistingTargetPid();
      const res = await apiJson("/api/portal/ytlite/resolve", {
        method: "POST", body: JSON.stringify({ url: clean, playlist_id: existingPid }),
      });
      lastMode = "resolve";
      resolvedMeta = { kind: res.kind, source_id: res.source_id, title: res.title || res.source_id || clean, url: clean };
      tracks = dedupTracks(Array.isArray(res && res.tracks) ? res.tracks : []);
      publicPlaylists = dedupPlaylists(Array.isArray(res && res.playlists) ? res.playlists : []);
      expandedPlId = "";
      hasMore = false;
      batchNameDraft = resolvedMeta.title;
      selectedVids.clear();
      for (const tr of tracks) if (tr.already_in_playlist && tr.video_id) existingIds.add(tr.video_id);
      render();
    }

    async function runOmni(rawInput) {
      const q = String(rawInput || "").trim();
      searchQuery = q;
      if (!q) return;
      if (looksLikeSource(q)) await doResolve(q);
      else await doSearch(1);
    }

    async function toggleExpandPlaylist(pl) {
      const pid = pl.playlist_id;
      if (expandedPlId === pid) { expandedPlId = ""; render(); return; }
      expandedPlId = pid;
      if (!plCache.has(pid)) {
        const existingPid = getExistingTargetPid();
        const qs = new URLSearchParams({ max_tracks: "30" });
        if (existingPid) qs.set("target_playlist_id", existingPid);
        const det = await apiJson(`/api/portal/ytlite/playlist/${encodeURIComponent(pid)}?${qs.toString()}`);
        plCache.set(pid, det);
      }
      render();
    }

    function buildTrackRow(tr, idx, list, selSet) {
      const existingPid = getExistingTargetPid();
      const inTarget = Boolean(existingPid && (tr.already_in_playlist || existingIds.has(tr.video_id)));
      const isPrevPlaying = Boolean(previewVideoId && previewVideoId === tr.video_id);
      const row = el("div", "preview-track-row");
      const meta = el("div", "preview-track-meta");
      const cb = Object.assign(el("input"), { type: "checkbox", checked: selSet.has(tr.video_id) });
      cb.setAttribute("aria-label", `選取 ${tr.title}`);
      cb.addEventListener("change", () => {
        if (cb.checked) selSet.add(tr.video_id); else selSet.delete(tr.video_id);
        render();
      });
      meta.appendChild(cb);
      meta.appendChild(el("span", null, `${tr.title} · ${tr.author || "YouTube"}（${fmtDur(tr.length_seconds)}）`));
      if (inTarget) meta.appendChild(el("span", "badge badge-ok", "已加入 ✓"));

      const acts = el("div", "actions");
      const addLabel = existingPid ? `＋ 加入「${getTargetName()}」` : "＋ 建立並加入";
      const addBtn = Object.assign(el("button", "btn btn-sm btn-primary", addLabel), { type: "button" });
      addBtn.addEventListener("click", () => runBusy(addBtn, "加入中…", () => addTracksToTarget([tr])));

      const prevBtn = Object.assign(el("button", isPrevPlaying ? "btn btn-sm btn-primary" : "btn btn-sm", isPrevPlaying ? "⏹ 停止" : "▶ 網頁試聽"), { type: "button" });
      prevBtn.setAttribute("aria-label", isPrevPlaying ? `停止試聽 ${tr.title}` : `網頁試聽 ${tr.title}`);
      prevBtn.addEventListener("click", () => previewTrack(tr));

      const det = el("details", "action-overflow");
      const sum = Object.assign(el("summary", null), { title: "更多操作" });
      sum.setAttribute("aria-label", "更多操作");
      sum.appendChild(svgIcon("M12 12h.01M19 12h.01M5 12h.01"));
      const menu = el("div", "action-overflow-menu");
      const b2 = Object.assign(el("button", "btn btn-sm", "▶ 投放到音箱"), { type: "button" });
      b2.addEventListener("click", () => { det.open = false; playOnSpeaker(tr, idx, list); });
      const b3 = Object.assign(el("button", "btn btn-sm", "⏰ 設為鬧鐘"), { type: "button" });
      b3.addEventListener("click", () => { det.open = false; bindAlarm(tr); });
      for (const b of [b2, b3]) menu.appendChild(b);
      det.appendChild(sum); det.appendChild(menu);

      acts.appendChild(addBtn); acts.appendChild(prevBtn); acts.appendChild(det);
      row.appendChild(meta); row.appendChild(acts);
      return row;
    }

    function renderTargetBar() {
      const creatingNew = !getExistingTargetPid();
      const bar = el("div", "omni-target-bar section-gap-sm");
      const lbl = el("label", "omni-target-label", "加入目標：");
      lbl.setAttribute("for", targetSelectId);
      const sel = Object.assign(document.createElement("select"), { id: targetSelectId });
      sel.setAttribute("aria-label", "目標播放清單");
      for (const p of playlists) sel.appendChild(new Option(`${p.name}（${p.item_count || 0}）`, p.playlist_id));
      sel.appendChild(new Option("＋ 新建歌單…", NEW_SENTINEL));
      sel.value = creatingNew ? NEW_SENTINEL : targetPid;
      sel.addEventListener("change", async () => {
        targetPid = sel.value || NEW_SENTINEL;
        await refreshTargetIds(getExistingTargetPid());
        render();
        if (targetPid === NEW_SENTINEL) {
          const inp = document.getElementById(newNameInputId);
          if (inp && typeof inp.focus === "function") inp.focus();
        }
      });
      const newInp = Object.assign(el("input", creatingNew ? "omni-new-pl-input is-active" : "omni-new-pl-input"), {
        id: newNameInputId, type: "text", value: newPlNameDraft,
        placeholder: creatingNew ? "輸入新播放清單名稱（必填）" : "新歌單名稱（例：希希歌單）",
      });
      newInp.setAttribute("aria-label", "新播放清單名稱");
      newInp.addEventListener("input", () => { newPlNameDraft = newInp.value; });
      const newBtn = Object.assign(el("button", "btn btn-sm", "＋ 建立歌單"), { id: newCreateBtnId, type: "button" });
      newBtn.addEventListener("click", () => runBusy(newBtn, "建立中…", async () => {
        const name = String(newInp.value || "").trim();
        if (!name) {
          banner("請先輸入新播放清單名稱，或從下拉選單挑選既有清單。", true);
          if (typeof newInp.focus === "function") newInp.focus();
          return;
        }
        const created = await apiJson("/api/portal/playlists", { method: "POST", body: JSON.stringify({ name }) });
        newPlNameDraft = "";
        newInp.value = "";
        const pid = created && created.playlist ? created.playlist.playlist_id : "";
        await loadPlaylists(pid);
        if (typeof onPlaylistMutated === "function") await onPlaylistMutated(pid);
      }));
      for (const n of [lbl, sel, newInp, newBtn]) bar.appendChild(n);
      bodyWrap.appendChild(bar);
    }

    function renderPlaylistCards() {
      if (!publicPlaylists.length) return;
      bodyWrap.appendChild(el("div", "omni-section-title", "公開播放清單"));
      const existingPid = getExistingTargetPid();
      for (const pl of publicPlaylists) {
        const card = el("div", "omni-pl-card");
        const head = el("div", "omni-pl-head");
        const info = el("div", "preview-track-meta");
        info.appendChild(el("strong", null, pl.title || pl.playlist_id));
        info.appendChild(el("span", "muted", `${pl.author || "YouTube"} · ${pl.video_count || 0} 首`));
        const acts = el("div", "actions");
        const isExp = expandedPlId === pl.playlist_id;
        const expBtn = Object.assign(el("button", "btn btn-sm", isExp ? "收合曲目" : "展開曲目"), { type: "button" });
        expBtn.addEventListener("click", () => runBusy(expBtn, "讀取中…", async () => {
          try { await toggleExpandPlaylist(pl); } catch (err) { banner(err.message || "讀取清單失敗", true); }
        }));
        const impBtn = Object.assign(el("button", "btn btn-sm btn-primary", "一鍵匯入"), { type: "button" });
        impBtn.addEventListener("click", () => runBusy(impBtn, "匯入中…", async () => {
          try { await importFullPlaylist(`https://www.youtube.com/playlist?list=${pl.playlist_id}`, pl.title); }
          catch (err) { banner(err.message || "匯入失敗", true); }
        }));
        acts.appendChild(expBtn); acts.appendChild(impBtn);
        head.appendChild(info); head.appendChild(acts); card.appendChild(head);

        if (isExp && plCache.has(pl.playlist_id)) {
          const det = plCache.get(pl.playlist_id);
          const subTracks = Array.isArray(det && det.tracks) ? det.tracks : [];
          let selSet = plSelected.get(pl.playlist_id);
          if (!selSet) { selSet = new Set(); plSelected.set(pl.playlist_id, selSet); }
          const sub = el("div", "omni-pl-sub");
          if (selSet.size > 0) {
            const sb = el("div", "batch-action-bar");
            sb.appendChild(el("strong", null, `已選 ${selSet.size} 首`));
            const mkBtn = Object.assign(el("button", "btn btn-sm btn-primary", `以所選建立「${pl.title || pl.playlist_id}」`), { type: "button" });
            mkBtn.addEventListener("click", () => runBusy(mkBtn, "建立中…", () => createPlaylistWithTracks(pl.title, subTracks.filter((t) => selSet.has(t.video_id)), `https://www.youtube.com/playlist?list=${pl.playlist_id}`)));
            sb.appendChild(mkBtn);
            if (existingPid) {
              const addPlSel = Object.assign(el("button", "btn btn-sm", `＋ 加入「${getTargetName()}」`), { type: "button" });
              addPlSel.addEventListener("click", () => runBusy(addPlSel, "加入中…", () => addTracksToTarget(subTracks.filter((t) => selSet.has(t.video_id)))));
              sb.appendChild(addPlSel);
            }
            sub.appendChild(sb);
          }
          subTracks.forEach((tr, i) => sub.appendChild(buildTrackRow(tr, i, subTracks, selSet)));
          card.appendChild(sub);
        }
        bodyWrap.appendChild(card);
      }
    }

    function render() {
      ensureRootContainers();
      bodyWrap.replaceChildren();
      if (!compact) bodyWrap.appendChild(el("h2", null, "探索與搜尋（YouTube 選曲加入歌單）"));
      renderTargetBar();

      const form = el("form", "omni-bar section-gap-sm");
      const qInp = Object.assign(el("input"), {
        id: searchInputId, type: "search", value: searchQuery, required: true,
        placeholder: "搜尋 YouTube 歌單／歌曲，或貼上影片、清單、頻道網址",
      });
      qInp.setAttribute("aria-label", "搜尋 YouTube 歌單、歌曲或貼上網址");
      const sBtn = Object.assign(el("button", "btn btn-primary", "搜尋"), { id: searchBtnId, type: "submit" });
      form.addEventListener("submit", (ev) => {
        ev.preventDefault();
        return runBusy(sBtn, "載入中…", async () => {
          try { await runOmni(qInp.value || ""); } catch (err) { banner(err.message || "搜尋或解析失敗", true); }
        });
      });
      form.appendChild(qInp); form.appendChild(sBtn);
      if (tracks.length) {
        const playAll = Object.assign(el("button", "btn btn-sm", "▶ 全部連播（音箱）"), { type: "button" });
        playAll.addEventListener("click", () => playOnSpeaker(tracks[0], 0, tracks));
        form.appendChild(playAll);
      }
      bodyWrap.appendChild(form);

      if (resolvedMeta) {
        const rc = el("div", "omni-pl-card");
        const rh = el("div", "omni-pl-head");
        const rm = el("div", "preview-track-meta");
        rm.appendChild(el("strong", null, resolvedMeta.title));
        rm.appendChild(el("span", "muted", `${tracks.length} 首`));
        const ra = el("div", "actions");
        const impAll = Object.assign(el("button", "btn btn-sm btn-primary", `一鍵匯入「${resolvedMeta.title}」`), { type: "button" });
        impAll.addEventListener("click", () => runBusy(impAll, "匯入中…", async () => {
          try { await importFullPlaylist(resolvedMeta.url, resolvedMeta.title); }
          catch (err) { banner(err.message || "匯入失敗", true); }
        }));
        ra.appendChild(impAll); rh.appendChild(rm); rh.appendChild(ra); rc.appendChild(rh);
        bodyWrap.appendChild(rc);
      }

      renderPlaylistCards();

      const existingPid = getExistingTargetPid();
      if (selectedVids.size > 0) {
        const bBar = el("div", "batch-action-bar section-gap-sm");
        bBar.appendChild(el("strong", null, `已選 ${selectedVids.size} 首`));
        const nameInp = Object.assign(el("input", "omni-batch-name"), { type: "text", value: batchNameDraft, placeholder: "新播放清單名稱" });
        nameInp.setAttribute("aria-label", "以所選曲目建立的新清單名稱");
        nameInp.addEventListener("input", () => { batchNameDraft = nameInp.value; });
        const mkBtn = Object.assign(el("button", "btn btn-sm btn-primary", "以所選建立新清單"), { type: "button" });
        mkBtn.addEventListener("click", () => runBusy(mkBtn, "建立中…", async () => {
          const clean = String(nameInp.value || "").trim();
          if (!clean) {
            banner("請先輸入新播放清單名稱，或從下拉選單挑選既有清單。", true);
            if (typeof nameInp.focus === "function") nameInp.focus();
            return;
          }
          await createPlaylistWithTracks(clean, tracks.filter((t) => selectedVids.has(t.video_id)), resolvedMeta ? resolvedMeta.url : "");
        }));
        bBar.appendChild(nameInp); bBar.appendChild(mkBtn);
        if (existingPid) {
          const addSel = Object.assign(el("button", "btn btn-sm", `＋ 加入「${getTargetName()}」`), { type: "button" });
          addSel.addEventListener("click", () => runBusy(addSel, "加入中…", () => addTracksToTarget(tracks.filter((t) => selectedVids.has(t.video_id)))));
          bBar.appendChild(addSel);
        }
        bodyWrap.appendChild(bBar);
      }

      if (tracks.length) {
        if (publicPlaylists.length) bodyWrap.appendChild(el("div", "omni-section-title", "相關影片"));
        const list = el("div", "section-gap-sm");
        tracks.forEach((tr, idx) => list.appendChild(buildTrackRow(tr, idx, tracks, selectedVids)));
        bodyWrap.appendChild(list);
      }

      if (lastMode === "search" && hasMore) {
        const moreBtn = Object.assign(el("button", "btn btn-sm section-gap-sm", "載入更多"), { type: "button" });
        moreBtn.addEventListener("click", () => runBusy(moreBtn, "載入中…", () => doSearch(searchPage + 1)));
        bodyWrap.appendChild(moreBtn);
      }
    }

    loadPlaylists();
    render();
    return {
      reloadTargetPlaylists: (preferId) => loadPlaylists(preferId),
      setTracks: (list) => { tracks = dedupTracks(Array.isArray(list) ? list : []); render(); },
    };
  };
})();
