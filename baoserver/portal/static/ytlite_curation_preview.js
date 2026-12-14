/* Extracted preview player & track/playlist card builders for ytlite_curation (M3.1). */
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  const iconApi = () => globalThis.BaoPortalIcons || null;
  function setBtn(btn, iconName, textLabel) {
    const api = iconApi();
    if (api && typeof api.setIconButton === "function") return api.setIconButton(btn, iconName, textLabel, 16);
    btn.textContent = textLabel || "";
    return btn;
  }
  function attachTip(btn, lbl) {
    const api = iconApi();
    if (api && typeof api.attachTooltip === "function") return api.attachTooltip(btn, lbl);
    btn.setAttribute("aria-label", lbl);
    btn.setAttribute("data-tooltip", lbl);
    return btn;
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

  const fmtDur = (sec) => { const n = Math.max(0, Number(sec || 0) | 0); return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`; };
  function looksLikeSource(raw) {
    const s = String(raw || "").trim();
    if (!s) return false;
    if (/^https?:\/\//i.test(s) || /^www\./i.test(s) || /youtu\.be\//i.test(s) || /youtube\.com\//i.test(s)) return true;
    return /^(UC[A-Za-z0-9_-]{22}|(?:PL|RD|UU|LL|OL)[A-Za-z0-9_-]{8,}|@[A-Za-z0-9_.-]{2,}|[A-Za-z0-9_-]{11})$/.test(s);
  }

  function createBrowserPreviewPlayer({ compact, banner, onChange }) {
    let previewVideoId = "";
    const playerWrap = Object.assign(el("div", "omni-browser-player"), { hidden: true });
    const playerMeta = el("div", "omni-browser-player-meta"), playerTitleEl = el("div", "omni-preview-title"), playerStateEl = el("span", "muted omni-preview-state");
    playerMeta.appendChild(playerTitleEl); playerMeta.appendChild(playerStateEl);
    const playerCtrl = el("div", "omni-browser-player-ctrl");
    const audioEl = Object.assign(el("audio"), { controls: true, preload: "metadata" });
    audioEl.setAttribute("aria-label", "網頁試聽音訊播放器");
    const stopPreviewBtn = setBtn(Object.assign(el("button", "btn btn-sm"), { type: "button", id: `${compact ? "studio" : "cur"}-preview-stop` }), "stop", "停止");
    stopPreviewBtn.setAttribute("aria-label", "停止網頁試聽");
    function stop() {
      previewVideoId = "";
      if (typeof audioEl.pause === "function") audioEl.pause();
      if (typeof audioEl.removeAttribute === "function") audioEl.removeAttribute("src");
      else audioEl.src = "";
      playerWrap.hidden = true;
      onChange();
    }
    stopPreviewBtn.addEventListener("click", stop);
    playerCtrl.appendChild(audioEl); playerCtrl.appendChild(stopPreviewBtn);
    playerWrap.appendChild(playerMeta); playerWrap.appendChild(playerCtrl);
    audioEl.addEventListener("playing", () => { if (previewVideoId) playerStateEl.textContent = "正在網頁試聽（不投放音箱）"; });
    audioEl.addEventListener("pause", () => { if (previewVideoId && !audioEl.ended) playerStateEl.textContent = "已暫停"; });
    audioEl.addEventListener("ended", stop);
    audioEl.addEventListener("error", () => {
      if (!previewVideoId) return;
      playerStateEl.textContent = "網頁試聽音訊載入失敗";
      banner("網頁試聽音訊載入失敗，請稍後再試。", true);
    });
    return {
      playerWrap,
      getActiveId: () => previewVideoId,
      toggle(tr) {
        const vid = String((tr && tr.video_id) || "").trim();
        if (!vid) return;
        if (previewVideoId === vid) { stop(); return; }
        previewVideoId = vid;
        playerTitleEl.textContent = `網頁試聽：${String(tr.title || vid)}${tr.author ? ` · ${tr.author}` : ""}`;
        playerStateEl.textContent = "載入音訊中…";
        playerWrap.hidden = false;
        audioEl.src = `/api/portal/ytlite/preview/${encodeURIComponent(vid)}`;
        if (typeof audioEl.load === "function") audioEl.load();
        if (typeof audioEl.play === "function") {
          Promise.resolve(audioEl.play()).catch(() => { if (previewVideoId === vid) playerStateEl.textContent = "請點擊播放器開始試聽"; });
        }
        onChange();
      },
    };
  }

  function buildTrackRow(opts) {
    const { tr, idx, list, selSet, existingPid, existingIds, targetName, activePreviewId, runBusy, onAdd, onPreview, onPlaySpeaker, onBindAlarm, onRender } = opts;
    const inTarget = Boolean(existingPid && (tr.already_in_playlist || existingIds.has(tr.video_id)));
    const isPrevPlaying = Boolean(activePreviewId && activePreviewId === tr.video_id);
    const row = el("div", "preview-track-row"), meta = el("div", "preview-track-meta");
    const cb = Object.assign(el("input"), { type: "checkbox", checked: selSet.has(tr.video_id) });
    cb.setAttribute("aria-label", `選取 ${tr.title}`);
    cb.addEventListener("change", () => { if (cb.checked) selSet.add(tr.video_id); else selSet.delete(tr.video_id); onRender(); });
    meta.appendChild(cb);
    meta.appendChild(el("span", null, `${tr.title} · ${tr.author || "YouTube"}（${fmtDur(tr.length_seconds)}）`));
    if (inTarget) meta.appendChild(setBtn(el("span", "badge badge-ok"), "check", "已加入"));

    const acts = el("div", "actions");
    const addTip = existingPid ? `加到《${targetName}》` : "建立並加到新播放清單";
    const addBtn = attachTip(setBtn(Object.assign(el("button", "btn btn-sm btn-primary btn-icon btn-icon-only"), { type: "button" }), "plus", ""), addTip);
    addBtn.setAttribute("data-tooltip-align", "end");
    addBtn.addEventListener("click", () => runBusy(addBtn, null, async () => {
      try {
        await onAdd([tr]);
      } finally {
        setBtn(addBtn, "plus", "");
        attachTip(addBtn, addTip);
      }
    }));
    const prevTip = isPrevPlaying ? "停止試聽" : "網頁試聽";
    const prevBtn = attachTip(setBtn(Object.assign(el("button", isPrevPlaying ? "btn btn-sm btn-primary btn-icon btn-icon-only" : "btn btn-sm btn-icon btn-icon-only"), { type: "button" }), isPrevPlaying ? "stop" : "headphones", ""), prevTip);
    prevBtn.setAttribute("aria-label", isPrevPlaying ? `停止試聽 ${tr.title}` : `網頁試聽 ${tr.title}`);
    prevBtn.setAttribute("data-tooltip-align", "end");
    prevBtn.addEventListener("click", () => onPreview(tr));

    const api = iconApi();
    const overflow = api && typeof api.makeOverflowMenu === "function"
      ? api.makeOverflowMenu([
          { label: "投放到音箱", onClick: () => onPlaySpeaker(tr, idx, list) },
          { label: "設為鬧鐘", onClick: () => onBindAlarm(tr) },
        ])
      : el("div", "actions");
    if (!api) {
      for (const [lbl, fn] of [["投放到音箱", () => onPlaySpeaker(tr, idx, list)], ["設為鬧鐘", () => onBindAlarm(tr)]]) {
        const b = Object.assign(el("button", "btn btn-sm", lbl), { type: "button" }); b.addEventListener("click", fn); overflow.appendChild(b);
      }
    }
    acts.appendChild(addBtn); acts.appendChild(prevBtn); acts.appendChild(overflow);
    row.appendChild(meta); row.appendChild(acts);
    return row;
  }

  function buildPlaylistCard(opts) {
    const { pl, isExp, cachedDet, existingPid, targetName, selMap, runBusy, banner, onToggleExpand, onImportAll, onCreateWithTracks, onAddTracks, renderSubRow } = opts;
    const card = el("div", "omni-pl-card"), head = el("div", "omni-pl-head"), info = el("div", "preview-track-meta");
    info.appendChild(el("strong", null, pl.title || pl.playlist_id));
    info.appendChild(el("span", "muted", `${pl.author || "YouTube"} · ${pl.video_count || 0} 首`));
    const acts = el("div", "actions");
    const expBtn = Object.assign(el("button", "btn btn-sm", isExp ? "收合曲目" : "展開曲目"), { type: "button" });
    expBtn.addEventListener("click", () => runBusy(expBtn, "讀取中…", async () => { try { await onToggleExpand(pl); } catch (err) { banner(err.message || "讀取清單失敗", true); } }));
    const impBtn = attachTip(Object.assign(el("button", "btn btn-sm btn-primary", "一鍵匯入"), { type: "button" }), existingPid ? `一鍵匯入至《${targetName}》` : "一鍵匯入為新播放清單");
    impBtn.setAttribute("data-tooltip-align", "end");
    impBtn.addEventListener("click", () => runBusy(impBtn, "匯入中…", async () => { try { await onImportAll(`https://www.youtube.com/playlist?list=${pl.playlist_id}`, pl.title); } catch (err) { banner(err.message || "匯入失敗", true); } }));
    acts.appendChild(expBtn); acts.appendChild(impBtn); head.appendChild(info); head.appendChild(acts); card.appendChild(head);
    if (isExp && cachedDet) {
      const rawSubTracks = Array.isArray(cachedDet.tracks) ? cachedDet.tracks : [];
      const seenSubVids = new Set();
      const subTracks = rawSubTracks.filter((t) => {
        const v = String((t && t.video_id) || "").trim();
        if (v) {
          if (seenSubVids.has(v)) return false;
          seenSubVids.add(v);
        }
        return true;
      });
      let selSet = selMap.get(pl.playlist_id);
      if (!selSet) { selSet = new Set(); selMap.set(pl.playlist_id, selSet); }
      const sub = el("div", "omni-pl-sub");
      if (selSet.size > 0) {
        const sb = el("div", "batch-action-bar");
        sb.appendChild(el("strong", null, `已選 ${selSet.size} 首`));
        const mkBtn = Object.assign(el("button", "btn btn-sm btn-primary", `以所選建立「${pl.title || pl.playlist_id}」`), { type: "button" });
        mkBtn.addEventListener("click", () => runBusy(mkBtn, "建立中…", () => onCreateWithTracks(pl.title, subTracks.filter((t) => selSet.has(t.video_id)), `https://www.youtube.com/playlist?list=${pl.playlist_id}`)));
        sb.appendChild(mkBtn);
        if (existingPid) {
          const addPlSel = Object.assign(el("button", "btn btn-sm", `加入「${targetName}」`), { type: "button" });
          addPlSel.addEventListener("click", () => runBusy(addPlSel, "加入中…", () => onAddTracks(subTracks.filter((t) => selSet.has(t.video_id)))));
          sb.appendChild(addPlSel);
        }
        sub.appendChild(sb);
      }
      subTracks.forEach((tr, i) => sub.appendChild(renderSubRow(tr, i, subTracks, selSet)));
      card.appendChild(sub);
    }
    return card;
  }

  globalThis.BaoYtliteCurationPreview = { dedupTracks, dedupPlaylists, fmtDur, looksLikeSource, createBrowserPreviewPlayer, buildTrackRow, buildPlaylistCard };
})();
