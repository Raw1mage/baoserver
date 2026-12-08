/* Pro Playback Studio: unified Queue & Playlists, immediate selection expansion, Discovery & collapsible History. */
(function () {
  const MODE_LABELS = { sequential: "順序", repeat_all: "全循環", repeat_one: "單曲", shuffle: "隨機" };
  const MODE_ORDER = ["sequential", "repeat_all", "repeat_one", "shuffle"];
  const INTERRUPT_LABELS = {
    wakeup: "語音喚醒中",
    alarm_local: "鬧鐘響鈴中",
    alarm_nag: "催促鬧鐘中",
    tts_broadcast: "語音廣播中",
    mcp_voice: "語音助理通話中",
  };
  const VALID_VID_RX = /^[A-Za-z0-9_-]{6,32}$/;
  const HISTORY_NEW_SENTINEL = "__new__";
  const HISTORY_TARGET_STORAGE_KEY = "bao_history_target_playlist_v1";
  const HISTORY_COLLAPSED_STORAGE_KEY = "bao_history_collapsed_v1";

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
    btn.textContent = lbl || "";
    return btn;
  }
  function attachTip(btn, lbl) {
    const api = ic();
    if (api && typeof api.attachTooltip === "function") return api.attachTooltip(btn, lbl);
    btn.setAttribute("aria-label", lbl);
    btn.setAttribute("data-tooltip", lbl);
    return btn;
  }

  function fmtDur(sec) {
    const n = Math.max(0, Number(sec) || 0);
    if (!n) return "-";
    return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;
  }

  function getMediaState(snap) {
    return String((snap && (snap.media_state || snap.play_state)) || "idle").toLowerCase();
  }

  function getStatusPrefix(snap) {
    const ms = getMediaState(snap);
    if (ms === "playing") return "播放中 · ";
    if (ms === "paused") return "已暫停 · ";
    if (ms === "interrupted") {
      const by = snap && (snap.interrupted_by || snap.interrupt_state);
      const reason = (by && INTERRUPT_LABELS[String(by).toLowerCase()]) || "";
      return reason ? `已中斷 · ${reason} · ` : "已中斷 · ";
    }
    if (ms === "stopped") return "已停止 · ";
    if (ms === "error") return snap && snap.error_code ? `錯誤（${snap.error_code}） · ` : "錯誤 · ";
    return "";
  }

  function lsGet(key) {
    try {
      if (typeof window !== "undefined" && window.localStorage && typeof window.localStorage.getItem === "function") {
        return String(window.localStorage.getItem(key) || "").trim();
      }
    } catch {}
    return "";
  }

  function lsSet(key, val) {
    try {
      if (typeof window !== "undefined" && window.localStorage && typeof window.localStorage.setItem === "function") {
        if (val !== "" && val !== null && val !== undefined) window.localStorage.setItem(key, String(val));
        else if (typeof window.localStorage.removeItem === "function") window.localStorage.removeItem(key);
      }
    } catch {}
  }

  globalThis.initPlaybackStudio = function initPlaybackStudio(ctx) {
    const { statusEl, apiJson, setBanner, confirmModal, withButtonBusy, getActiveDevid } = ctx;
    const runBusy = typeof withButtonBusy === "function" ? withButtonBusy : async (_b, _l, fn) => fn();
    const plRoot = document.getElementById("studio-playlists-root");
    const discRoot = document.getElementById("studio-discover-root");
    const histRoot = document.getElementById("studio-history-root");

    const resolveActiveDevid = () => {
      const d1 = typeof getActiveDevid === "function" ? getActiveDevid() : "";
      if (d1) return d1;
      const dock = globalThis.BaoGlobalDock || globalThis.BaoStickyPlayer;
      if (dock && typeof dock.getActiveDevid === "function") {
        const d2 = dock.getActiveDevid();
        if (d2) return d2;
      }
      const dockSel = document.getElementById("dock-dev-select");
      return (dockSel && dockSel.value) || "";
    };

    const dockInit = globalThis.BaoGlobalDock || globalThis.BaoStickyPlayer;
    let speakerSnap = (dockInit && typeof dockInit.getSnapshot === "function" && dockInit.getSnapshot()) || {
      play_state: "stopped",
      media_state: "idle",
      play_mode: "sequential",
      tracks: [],
    };
    let playlists = [], playlistsLoaded = false, activePlaylist = null, discoveryTracks = [], omniCtrl = null;
    const selectedIndices = new Set(), seqMap = new Map(), bootMap = new Map();
    let lastAnchorIdx = -1, selectModeActive = false, liveQueueExpanded = true, renameOpen = false;
    let plBody = null, queueHost = null, plHost = null, activeToastTrack = null;
    let historyItems = [], historyLoaded = false, historyError = false;
    let historyTargetPid = lsGet(HISTORY_TARGET_STORAGE_KEY), historyNewPlDraft = "";
    let historyCollapsed = lsGet(HISTORY_COLLAPSED_STORAGE_KEY) === "1" || lsGet(HISTORY_COLLAPSED_STORAGE_KEY) === "true";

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

    function applySpeakerSnapshot(devid, pb, bootIdRaw = "") {
      const curDev = resolveActiveDevid();
      if (curDev && devid && devid !== curDev) return false;
      if (!pb || typeof pb !== "object") return false;
      if (!shouldApplyPlayback(devid, pb, bootIdRaw)) return false;
      speakerSnap = pb;
      syncToastWithPlayback(devid, pb);
      if (queueHost) renderSpeakerQueue();
      syncPlaylistPlayingRows();
      return true;
    }

    function emitPlaybackUpdated(devid, res) {
      const pb = res && res.playback;
      const bootId = (res && res.server_boot_id) || (pb && pb.server_boot_id) || "";
      if (pb && !applySpeakerSnapshot(devid, pb, bootId)) return false;
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof globalThis.CustomEvent === "function") {
        window.dispatchEvent(new globalThis.CustomEvent("bao:playback-updated", { detail: { devid, playback: pb, server_boot_id: bootId } }));
      } else if (globalThis.BaoGlobalDock && pb) {
        globalThis.BaoGlobalDock.renderSnapshot(pb, bootId);
      }
      return true;
    }

    async function refreshSpeakerPlayback(devid = resolveActiveDevid()) {
      if (!devid) {
        speakerSnap = { play_state: "stopped", media_state: "idle", play_mode: "sequential", tracks: [] };
        if (queueHost) renderSpeakerQueue();
        syncPlaylistPlayingRows();
        return;
      }
      try {
        const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback`);
        if (res && res.playback) applySpeakerSnapshot(devid, res.playback, res.server_boot_id || "");
      } catch {}
    }

    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("bao:playback-updated", (ev) => {
        const det = (ev && ev.detail) || {};
        if (det.devid && det.playback) applySpeakerSnapshot(det.devid, det.playback, det.server_boot_id);
      });
      window.addEventListener("bao:device-telemetry", (ev) => {
        const det = (ev && ev.detail) || {};
        if (det.devid && det.playback) applySpeakerSnapshot(det.devid, det.playback, det.server_boot_id);
      });
      window.addEventListener("bao:device-changed", (ev) => {
        const det = (ev && ev.detail) || {};
        refreshSpeakerPlayback(det.devid || resolveActiveDevid());
      });
    }

    const previewInBrowser = (tr, list = null, idx = 0) => {
      const dock = globalThis.BaoGlobalDock || globalThis.BaoStickyPlayer;
      if (dock && typeof dock.playBrowserTrack === "function") dock.playBrowserTrack(tr, list, idx);
    };

    async function speakerPlay(payload) {
      const devid = resolveActiveDevid();
      if (!devid) { setBanner(statusEl, "請先配對並選擇要投放的音箱。", true); return; }
      try {
        const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/play`, { method: "POST", body: JSON.stringify(payload) });
        const playedTrack = (res && res.track) || currentTrackFromSnap(res && res.playback) || null;
        const fallbackTrack = (payload && Array.isArray(payload.tracks) && payload.tracks[Number(payload.index || 0)]) || payload || null;
        emitPlaybackUpdated(devid, res);
        activeToastTrack = {
          devid,
          video_id: (playedTrack && playedTrack.video_id) || (fallbackTrack && fallbackTrack.video_id) || "",
          title: (playedTrack && playedTrack.title) || (fallbackTrack && fallbackTrack.title) || "",
        };
        setBanner(statusEl, `已投放「${(res.track && res.track.title) || activeToastTrack.title || ""}」至音箱。`);
      } catch (err) {
        activeToastTrack = null;
        setBanner(statusEl, err.message || "投放音箱失敗", true);
      }
    }

    async function runQueueAction(action, body) {
      const devid = resolveActiveDevid();
      if (!devid) { setBanner(statusEl, "請先選擇要控制的音箱。", true); return null; }
      try {
        const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/${action}`, { method: "POST", body: JSON.stringify(body || {}) });
        emitPlaybackUpdated(devid, res);
        return res;
      } catch (err) {
        setBanner(statusEl, (err && err.message) || "佇列操作失敗", true);
        return null;
      }
    }

    async function setTrackAsAlarm(tr) {
      const devid = resolveActiveDevid();
      if (!devid) { setBanner(statusEl, "請先選擇要設定鬧鐘的音箱。", true); return; }
      try {
        const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/set-alarm`, {
          method: "POST",
          body: JSON.stringify({ video_id: tr.video_id, title: tr.title, time_hhmm: "07:30", label: String(tr.title || "").slice(0, 32) }),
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
        playlistsLoaded = true;
        if (historyTargetPid && historyTargetPid !== HISTORY_NEW_SENTINEL && !playlists.some((p) => p.playlist_id === historyTargetPid)) {
          historyTargetPid = "";
          lsSet(HISTORY_TARGET_STORAGE_KEY, "");
        }
        const targetPid = selectPid || (activePlaylist && activePlaylist.playlist_id) || (playlists[0] && playlists[0].playlist_id) || "";
        if (targetPid && playlists.some((p) => p.playlist_id === targetPid)) {
          const det = await apiJson(`/api/portal/playlists/${encodeURIComponent(targetPid)}`);
          activePlaylist = det.playlist || null;
        } else {
          activePlaylist = null;
        }
        selectedIndices.clear();
        lastAnchorIdx = -1;
        renameOpen = false;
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
      top.appendChild(el("h2", null, "佇列與歌單"));
      const topActs = el("div", "actions");
      const discoverLink = el("a", "btn btn-sm btn-primary", "＋ 前往探索找歌");
      discoverLink.setAttribute("href", "#discover");
      const selBtn = Object.assign(el("button", selectModeActive ? "btn btn-sm btn-primary" : "btn btn-sm", selectModeActive ? "完成多選" : "多選操作"), { id: "select-mode-btn", type: "button" });
      selBtn.addEventListener("click", () => {
        selectModeActive = !selectModeActive;
        if (!selectModeActive) selectedIndices.clear();
        renderStudioPlaylists();
      });
      topActs.appendChild(discoverLink);
      topActs.appendChild(selBtn);
      top.appendChild(topActs);
      plBody = Object.assign(el("div"), { id: "studio-playlists-body" });
      queueHost = Object.assign(el("div", "studio-queue-panel"), { id: "studio-queue-panel" });
      plHost = Object.assign(el("div", "studio-playlist-panel section-gap-sm"), { id: "studio-playlist-panel" });
      plBody.appendChild(queueHost);
      plBody.appendChild(plHost);
      plRoot.appendChild(top);
      plRoot.appendChild(plBody);
    }

    function syncPlaylistPlayingRows() {
      if (!plHost || !activePlaylist) return;
      const cur = currentTrackFromSnap(speakerSnap);
      const isPlaying = getMediaState(speakerSnap) === "playing";
      const curVid = cur ? String(cur.video_id || "") : "";
      if (typeof plHost.querySelectorAll !== "function") return;
      plHost.querySelectorAll("tr.track-row").forEach((tr) => {
        const vid = tr.getAttribute ? tr.getAttribute("data-video-id") : "";
        tr.classList.toggle("is-playing", Boolean(isPlaying && curVid && vid === curVid));
      });
    }

    function renderSpeakerQueue() {
      if (!plRoot) return;
      ensureStudioContainers();
      queueHost.replaceChildren();
      const devid = resolveActiveDevid();
      const cur = currentTrackFromSnap(speakerSnap);
      const ms = getMediaState(speakerSnap);
      const statusPfx = getStatusPrefix(speakerSnap);
      const qTracks = Array.isArray(speakerSnap.tracks) ? speakerSnap.tracks : [];

      const qHead = el("div", "studio-queue-head");
      const qTitleWrap = el("div", "studio-queue-summary");
      qTitleWrap.appendChild(el("strong", null, "音箱目前佇列"));
      const summaryTxt = !devid
        ? "尚未選擇音箱"
        : !qTracks.length
          ? "目前佇列為空，可直接選擇清單或曲目投放。"
          : `共 ${qTracks.length} 首${cur ? ` · ${statusPfx}${cur.title}` : ""}`;
      qTitleWrap.appendChild(el("span", "muted", summaryTxt));

      const qActs = el("div", "actions");
      const nextMode = MODE_ORDER[(MODE_ORDER.indexOf(speakerSnap.play_mode || "sequential") + 1) % MODE_ORDER.length];
      const modeBtn = Object.assign(el("button", "btn btn-sm", MODE_LABELS[speakerSnap.play_mode || "sequential"] || "順序"), { id: "studio-mode-btn", type: "button", disabled: !devid });
      modeBtn.setAttribute("aria-label", "切換播放模式");
      modeBtn.addEventListener("click", () => runQueueAction("mode", { play_mode: nextMode }));

      const alarmBtn = setBtn(Object.assign(el("button", "btn btn-sm"), { id: "studio-alarm-btn", type: "button", disabled: !devid || !cur || !cur.video_id }), "alarm", "設為鬧鐘");
      alarmBtn.addEventListener("click", () => runBusy(alarmBtn, "設定中…", async () => {
        try {
          if (cur && cur.video_id) await setTrackAsAlarm(cur);
        } finally {
          setBtn(alarmBtn, "alarm", "設為鬧鐘");
        }
      }));

      const clearQBtn = setBtn(Object.assign(el("button", "btn btn-sm btn-danger"), { id: "studio-clear-queue-btn", type: "button", disabled: !devid || !qTracks.length }), "trash", "清空佇列");
      clearQBtn.addEventListener("click", async () => {
        await runQueueAction("queue", { action: "clear" });
      });

      for (const b of [modeBtn, alarmBtn, clearQBtn]) qActs.appendChild(b);
      if (qTracks.length > 0) {
        const qToggleBtn = setBtn(
          Object.assign(el("button", "btn btn-sm"), { id: "studio-queue-toggle-btn", type: "button" }),
          liveQueueExpanded ? "chevronUp" : "chevronDown",
          liveQueueExpanded ? "收合佇列" : `展開佇列（${qTracks.length}）`,
          14
        );
        qToggleBtn.setAttribute("aria-expanded", String(liveQueueExpanded));
        qToggleBtn.addEventListener("click", () => {
          liveQueueExpanded = !liveQueueExpanded;
          renderSpeakerQueue();
        });
        qActs.appendChild(qToggleBtn);
      }
      qHead.appendChild(qTitleWrap);
      qHead.appendChild(qActs);
      queueHost.appendChild(qHead);

      if (!qTracks.length || !liveQueueExpanded) return;
      const qListEl = Object.assign(el("div", "dock-queue-list section-gap-sm"), { id: "studio-queue-list" });
      const rowPrefix = statusPfx || "目前 · ";
      for (const tr of qTracks) {
        const row = el("div", "cred-item");
        row.appendChild(el("span", "history-track-title", `${tr.is_current ? rowPrefix : `${tr.index + 1}. `}${tr.title}`));
        const acts = el("div", "actions");
        const isLivePlaying = Boolean(tr.is_current) && ms === "playing";
        const jBtn = Object.assign(el("button", "btn btn-sm", isLivePlaying ? "播放中" : "播放"), { type: "button", disabled: isLivePlaying });
        jBtn.addEventListener("click", () => runQueueAction("jump", { index: tr.index }));
        const rBtn = Object.assign(el("button", "btn btn-sm btn-danger", "移除"), { type: "button" });
        rBtn.addEventListener("click", () => runQueueAction("queue", { action: "remove", index: tr.index }));
        acts.appendChild(jBtn);
        acts.appendChild(rBtn);
        row.appendChild(acts);
        qListEl.appendChild(row);
      }
      queueHost.appendChild(qListEl);
    }

    function renderStudioPlaylists() {
      if (!plRoot) return;
      ensureStudioContainers();
      renderSpeakerQueue();
      plHost.replaceChildren();
      const selBtn = document.getElementById("select-mode-btn");
      if (selBtn) {
        selBtn.className = selectModeActive ? "btn btn-sm btn-primary" : "btn btn-sm";
        selBtn.textContent = selectModeActive ? "完成多選" : "多選操作";
      }

      // Unified playlist dropdown selector — selecting immediately expands tracks without casting (BR_4)
      const plBar = el("div", "omni-target-bar studio-playlist-bar");
      const plLbl = el("label", "omni-target-label", "播放清單：");
      plLbl.setAttribute("for", "studio-playlist-select");
      const plSel = Object.assign(el("select"), { id: "studio-playlist-select" });
      plSel.setAttribute("aria-label", "選擇播放清單");
      if (!playlists.length) {
        plSel.appendChild(Object.assign(el("option", null, "尚無播放清單"), { value: "" }));
      } else {
        for (const pl of playlists) {
          plSel.appendChild(Object.assign(el("option", null, `${pl.name}${pl.alias ? ` (${pl.alias})` : ""}（${pl.item_count || 0}）`), { value: pl.playlist_id }));
        }
        plSel.value = (activePlaylist && activePlaylist.playlist_id) || playlists[0].playlist_id;
      }
      plSel.addEventListener("change", () => {
        if (plSel.value) reloadPlaylists(plSel.value);
      });
      plBar.appendChild(plLbl);
      plBar.appendChild(plSel);

      if (activePlaylist) {
        const playAllBtn = setBtn(Object.assign(el("button", "btn btn-sm btn-primary"), { id: "studio-cast-playlist-btn", type: "button" }), "play", "在音箱播放整份清單");
        playAllBtn.addEventListener("click", () => speakerPlay({ playlist_id: activePlaylist.playlist_id, index: 0 }));
        const renameBtn = Object.assign(el("button", "btn btn-sm", renameOpen ? "取消改名" : "重新命名"), { id: "studio-rename-pl-btn", type: "button" });
        renameBtn.addEventListener("click", () => { renameOpen = !renameOpen; renderStudioPlaylists(); });
        const delPlBtn = Object.assign(el("button", "btn btn-sm btn-danger", "刪除清單"), { id: "studio-delete-pl-btn", type: "button" });
        delPlBtn.addEventListener("click", async () => {
          if (!await confirmModal("刪除播放清單", `確定刪除「${activePlaylist.name}」？`)) return;
          await apiJson(`/api/portal/playlists/${encodeURIComponent(activePlaylist.playlist_id)}`, { method: "DELETE" });
          activePlaylist = null;
          await reloadPlaylists();
        });
        plBar.appendChild(playAllBtn);
        plBar.appendChild(renameBtn);
        plBar.appendChild(delPlBtn);
      }
      plHost.appendChild(plBar);

      if (renameOpen && activePlaylist) {
        const renForm = Object.assign(el("form", "media-inline-bar section-gap-sm"), { id: "pl-rename-form" });
        const renName = Object.assign(el("input"), { id: "pl-rename-name", type: "text", value: activePlaylist.name || "", placeholder: "播放清單名稱", required: true });
        const renAlias = Object.assign(el("input", "media-alias-inp"), { id: "pl-rename-alias", type: "text", value: activePlaylist.alias || "", placeholder: "語音別名（選填）" });
        const renSave = Object.assign(el("button", "btn btn-sm btn-primary", "儲存名稱"), { type: "submit" });
        for (const n of [renName, renAlias, renSave]) renForm.appendChild(n);
        renForm.addEventListener("submit", (ev) => {
          ev.preventDefault();
          return runBusy(renSave, "儲存中…", async () => {
            await apiJson(`/api/portal/playlists/${encodeURIComponent(activePlaylist.playlist_id)}`, {
              method: "PATCH",
              body: JSON.stringify({ name: renName.value.trim(), alias: renAlias.value.trim() }),
            });
            renameOpen = false;
            await reloadPlaylists(activePlaylist.playlist_id);
          });
        });
        plHost.appendChild(renForm);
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
          nameInp.value = "";
          aliasInp.value = "";
          await reloadPlaylists(res.playlist && res.playlist.playlist_id);
        });
      });
      secTools.appendChild(createForm);

      const impForm = Object.assign(el("form", "media-inline-bar section-gap-sm"), { id: "pl-import-form" });
      const impInp = Object.assign(el("input"), { id: "pl-import-source", type: "text", placeholder: "匯入 YouTube 清單網址 / Mix RD... / 影片網址 / M3U", required: true });
      const impBtn = Object.assign(el("button", "btn btn-sm", "匯入曲目"), { id: "pl-import-btn", type: "submit" });
      impForm.appendChild(impInp);
      impForm.appendChild(impBtn);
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
      plHost.appendChild(secTools);

      const tracksWrap = Object.assign(el("div", "section-gap-sm"), { id: "studio-playlist-tracks" });
      if (!activePlaylist) {
        tracksWrap.appendChild(el("p", "muted", "選擇或建立一個播放清單以展開曲目。"));
        plHost.appendChild(tracksWrap);
        return;
      }

      const items = Array.isArray(activePlaylist.items) ? activePlaylist.items : [];
      if (selectedIndices.size > 0) {
        const bar = el("div", "batch-action-bar");
        bar.appendChild(el("strong", null, `已選 ${selectedIndices.size} 首`));
        const chosen = () => Array.from(selectedIndices).sort((a, b) => a - b).map((i) => items[i]).filter(Boolean);
        const nextBtn = Object.assign(el("button", "btn btn-sm", "下一首插播"), { type: "button" });
        nextBtn.addEventListener("click", async () => {
          const devid = resolveActiveDevid();
          if (!devid) return;
          const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/queue`, { method: "POST", body: JSON.stringify({ action: "insert_next", tracks: chosen() }) });
          emitPlaybackUpdated(devid, res);
          setBanner(statusEl, "已將所選曲目插入下一首。");
        });
        const alarmSelBtn = Object.assign(el("button", "btn btn-sm", "設為鬧鐘鈴聲"), { type: "button" });
        alarmSelBtn.addEventListener("click", () => {
          const first = chosen()[0];
          if (first) return setTrackAsAlarm(first);
        });
        const delSelBtn = Object.assign(el("button", "btn btn-sm btn-danger", "從清單移除"), { type: "button" });
        delSelBtn.addEventListener("click", async () => {
          const picks = chosen();
          if (!picks.length || !await confirmModal("從清單移除", `確定要移除已選取的 ${picks.length} 首曲目嗎？`)) return;
          for (const it of picks) {
            await apiJson(`/api/portal/playlists/${encodeURIComponent(activePlaylist.playlist_id)}/items/${encodeURIComponent(it.item_id)}`, { method: "DELETE" });
          }
          await reloadPlaylists(activePlaylist.playlist_id);
        });
        for (const b of [nextBtn, alarmSelBtn, delSelBtn]) bar.appendChild(b);
        tracksWrap.appendChild(bar);
      }

      const curSnapTrack = currentTrackFromSnap(speakerSnap);
      const isPlayingNow = getMediaState(speakerSnap) === "playing";
      const curVid = curSnapTrack ? String(curSnapTrack.video_id || "") : "";
      const wrap = el("div", "excel-sheet-wrap");
      const table = el("table", "excel-sheet");
      const thead = document.createElement("thead");
      const htr = document.createElement("tr");
      for (const [cls, h] of [["", "選"], ["col-fold", "#"], ["", "標題"], ["col-fold", "頻道"], ["col-fold col-dur", "時間"], ["col-act", "操作"]]) htr.appendChild(el("th", cls || null, h));
      thead.appendChild(htr);
      const tbody = document.createElement("tbody");
      if (!items.length) {
        const etr = document.createElement("tr");
        const etd = el("td", "muted", "此清單尚無曲目。");
        etd.setAttribute("colspan", "6");
        etr.appendChild(etd);
        tbody.appendChild(etr);
      }
      items.forEach((it, idx) => {
        const playingMatch = Boolean(isPlayingNow && curVid && it.video_id === curVid);
        const tr = el("tr", `track-row${selectedIndices.has(idx) ? " is-selected" : ""}${playingMatch ? " is-playing" : ""}`);
        if (it.video_id) tr.setAttribute("data-video-id", it.video_id);
        const cb = Object.assign(el("input"), { type: "checkbox", checked: selectedIndices.has(idx) });
        cb.setAttribute("aria-label", `選取 ${it.title}`);
        cb.addEventListener("click", (ev) => {
          if (ev.shiftKey && lastAnchorIdx >= 0) {
            const lo = Math.min(lastAnchorIdx, idx), hi = Math.max(lastAnchorIdx, idx);
            for (let k = lo; k <= hi; k += 1) selectedIndices.add(k);
          } else {
            if (selectedIndices.has(idx)) selectedIndices.delete(idx);
            else selectedIndices.add(idx);
            lastAnchorIdx = idx;
          }
          renderStudioPlaylists();
        });
        const tdSel = document.createElement("td");
        tdSel.appendChild(cb);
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
        const pBrw = attachTip(setBtn(Object.assign(el("button", "btn btn-sm btn-icon btn-icon-only"), { type: "button" }), "headphones", ""), "網頁試聽");
        pBrw.setAttribute("data-tooltip-align", "end");
        pBrw.addEventListener("click", () => previewInBrowser(it, items, idx));
        const pSpk = attachTip(setBtn(Object.assign(el("button", "btn btn-sm btn-primary btn-icon btn-icon-only"), { type: "button" }), "broadcast", ""), "機上播放（投放音箱）");
        pSpk.setAttribute("data-tooltip-align", "end");
        pSpk.addEventListener("click", () => runBusy(pSpk, null, async () => {
          try {
            await speakerPlay({ playlist_id: activePlaylist.playlist_id, index: idx });
          } finally {
            setBtn(pSpk, "broadcast", "");
            attachTip(pSpk, "機上播放（投放音箱）");
          }
        }));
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
              { label: "上移", disabled: idx === 0, onClick: reorderUp },
              { label: "設為鬧鐘", onClick: () => setTrackAsAlarm(it) },
              { label: "移除曲目", className: "btn-danger", onClick: removeTrack },
            ])
          : Object.assign(el("button", "btn btn-sm btn-danger", "移除曲目"), { type: "button" });
        if (!api) more.addEventListener("click", removeTrack);
        acts.appendChild(pBrw);
        acts.appendChild(pSpk);
        acts.appendChild(more);
        tdAct.appendChild(acts);
        tr.appendChild(tdAct);
        tbody.appendChild(tr);
      });
      table.appendChild(thead);
      table.appendChild(tbody);
      wrap.appendChild(table);
      tracksWrap.appendChild(wrap);
      plHost.appendChild(tracksWrap);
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
            getActiveDevid: resolveActiveDevid,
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
        const pSpk = attachTip(setBtn(Object.assign(el("button", "btn btn-sm btn-primary btn-icon btn-icon-only"), { type: "button" }), "broadcast", ""), "機上播放（投放音箱）");
        pSpk.setAttribute("data-tooltip-align", "end");
        pSpk.addEventListener("click", () => runBusy(pSpk, null, async () => {
          try {
            await speakerPlay({ tracks: discoveryTracks, index: i, playlist_title: "探索動態佇列" });
          } finally {
            setBtn(pSpk, "broadcast", "");
            attachTip(pSpk, "機上播放（投放音箱）");
          }
        }));
        const pBrw = attachTip(setBtn(Object.assign(el("button", "btn btn-sm btn-icon btn-icon-only"), { type: "button" }), "headphones", ""), "網頁試聽");
        pBrw.setAttribute("data-tooltip-align", "end");
        pBrw.addEventListener("click", () => previewInBrowser(tr, discoveryTracks, i));
        const addTip = activePlaylist ? `加到《${activePlaylist.name}》` : "加到播放清單";
        const addBtn = attachTip(setBtn(Object.assign(el("button", "btn btn-sm btn-icon btn-icon-only"), { type: "button" }), "plus", ""), addTip);
        addBtn.setAttribute("data-tooltip-align", "end");
        addBtn.addEventListener("click", () => runBusy(addBtn, null, async () => {
          if (!activePlaylist) { setBanner(statusEl, "請先建立並選取一個播放清單。", true); return; }
          try {
            await apiJson(`/api/portal/playlists/${encodeURIComponent(activePlaylist.playlist_id)}/items`, { method: "POST", body: JSON.stringify({ items: [tr] }) });
            await reloadPlaylists(activePlaylist.playlist_id);
          } finally {
            setBtn(addBtn, "plus", "");
            attachTip(addBtn, addTip);
          }
        }));
        for (const b of [pSpk, pBrw, addBtn]) acts.appendChild(b);
        head.appendChild(acts);
        row.appendChild(head);
        list.appendChild(row);
      }
      discRoot.appendChild(list);
    }

    function getHistoryExistingPid() {
      if (historyTargetPid === HISTORY_NEW_SENTINEL) return "";
      if (historyTargetPid && (!playlistsLoaded || playlists.some((p) => p.playlist_id === historyTargetPid))) return historyTargetPid;
      if (activePlaylist && playlists.some((p) => p.playlist_id === activePlaylist.playlist_id)) return activePlaylist.playlist_id;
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

    async function addHistoryTrackToPlaylist(h, triggerBtn, newInp, addTooltip) {
      const vid = String((h && h.video_id) || "").trim();
      if (!VALID_VID_RX.test(vid)) return;
      return runBusy(triggerBtn, null, async () => {
        try {
          const targetPid = getHistoryExistingPid();
          if (targetPid) {
            const targetPl = playlists.find((p) => p.playlist_id === targetPid);
            const targetName = (targetPl && targetPl.name) || "播放清單";
            const res = await apiJson(`/api/portal/playlists/${encodeURIComponent(targetPid)}/items`, { method: "POST", body: JSON.stringify({ items: [historyItemToTrack(h)] }) });
            const added = Number((res && res.added_count) || 0);
            const skipped = Number((res && res.skipped_duplicates) || 0);
            historyTargetPid = targetPid;
            lsSet(HISTORY_TARGET_STORAGE_KEY, targetPid);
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
          const res = await apiJson("/api/portal/playlists", { method: "POST", body: JSON.stringify({ name: cleanNew, items: [historyItemToTrack(h)] }) });
          const createdPid = (res && res.playlist && res.playlist.playlist_id) || "";
          const createdName = (res && res.playlist && res.playlist.name) || cleanNew;
          historyNewPlDraft = "";
          if (createdPid) {
            historyTargetPid = createdPid;
            lsSet(HISTORY_TARGET_STORAGE_KEY, createdPid);
          }
          setBanner(statusEl, `已建立「${createdName}」並加入「${h.title || vid}」。`);
          await reloadPlaylists(createdPid);
        } catch (err) {
          setBanner(statusEl, (err && err.message) || "加入播放清單失敗", true);
        } finally {
          setBtn(triggerBtn, "plus", "");
          attachTip(triggerBtn, addTooltip || "建立並加到新播放清單");
        }
      });
    }

    function renderHistory() {
      if (!histRoot) return;
      histRoot.replaceChildren();
      if (histRoot.classList) histRoot.classList.toggle("is-collapsed", historyCollapsed);
      const head = el("div", "card-head");
      const titleText = historyCollapsed && historyItems.length ? `播放紀錄（${historyItems.length}）` : "播放紀錄";
      head.appendChild(el("h2", null, titleText));
      const headActs = el("div", "actions");
      const refBtn = Object.assign(el("button", "btn btn-sm", "重新整理"), { id: "history-refresh-btn", type: "button" });
      refBtn.addEventListener("click", loadHistory);
      const colBtn = setBtn(
        Object.assign(el("button", "btn btn-sm history-collapse-btn"), { id: "history-collapse-btn", type: "button" }),
        historyCollapsed ? "chevronDown" : "chevronUp",
        historyCollapsed ? "展開" : "收折",
        15
      );
      colBtn.setAttribute("aria-expanded", String(!historyCollapsed));
      colBtn.setAttribute("aria-controls", "studio-history-body");
      colBtn.addEventListener("click", () => {
        historyCollapsed = !historyCollapsed;
        lsSet(HISTORY_COLLAPSED_STORAGE_KEY, historyCollapsed ? "1" : "0");
        renderHistory();
      });
      headActs.appendChild(refBtn);
      headActs.appendChild(colBtn);
      head.appendChild(headActs);
      histRoot.appendChild(head);

      const histBody = Object.assign(el("div", historyCollapsed ? "studio-history-body hidden" : "studio-history-body"), {
        id: "studio-history-body",
        hidden: historyCollapsed,
      });
      histRoot.appendChild(histBody);

      if (historyError) { histBody.appendChild(el("p", "muted", "讀取播放紀錄失敗。")); return; }
      if (!historyItems.length) { histBody.appendChild(el("p", "muted", "尚無播放紀錄。")); return; }

      const currentTargetPid = getHistoryExistingPid();
      const creatingNew = !currentTargetPid;
      const targetPl = currentTargetPid ? playlists.find((p) => p.playlist_id === currentTargetPid) : null;
      const targetName = (targetPl && targetPl.name) || "播放清單";
      const addTooltip = currentTargetPid ? `加到《${targetName}》` : "建立並加到新播放清單";
      const targetBar = el("div", "omni-target-bar section-gap-sm");
      const lbl = el("label", "omni-target-label", "加入目標：");
      lbl.setAttribute("for", "history-target-playlist");
      const sel = Object.assign(el("select"), { id: "history-target-playlist" });
      sel.setAttribute("aria-label", "播放紀錄目標播放清單");
      for (const p of playlists) sel.appendChild(Object.assign(el("option", null, `${p.name}（${p.item_count || 0}）`), { value: p.playlist_id }));
      sel.appendChild(Object.assign(el("option", null, "＋ 新建歌單…"), { value: HISTORY_NEW_SENTINEL }));
      sel.value = creatingNew ? HISTORY_NEW_SENTINEL : currentTargetPid;
      sel.addEventListener("change", () => {
        historyTargetPid = sel.value || HISTORY_NEW_SENTINEL;
        lsSet(HISTORY_TARGET_STORAGE_KEY, historyTargetPid);
        renderHistory();
      });
      targetBar.appendChild(lbl);
      targetBar.appendChild(sel);

      let newInp = null;
      if (creatingNew) {
        newInp = Object.assign(el("input", "omni-new-pl-input is-active"), { id: "history-new-pl-name", type: "text", value: historyNewPlDraft, placeholder: "輸入新播放清單名稱（必填）" });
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
            if (createdPid) {
              historyTargetPid = createdPid;
              lsSet(HISTORY_TARGET_STORAGE_KEY, createdPid);
            }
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
      histBody.appendChild(targetBar);

      for (const h of historyItems) {
        const row = el("div", "queue-row");
        const top = el("div", "queue-row-head");
        top.appendChild(el("span", "history-track-title", `${h.title}（${h.source || "speaker"} · ${h.played_at || ""}）`));
        const acts = el("div", "actions history-row-actions");
        const vid = String((h && h.video_id) || "").trim();
        const canAct = VALID_VID_RX.test(vid);

        const pBrw = attachTip(setBtn(Object.assign(el("button", "btn btn-sm btn-icon btn-icon-only"), { type: "button", disabled: !canAct }), "headphones", ""), canAct ? "網頁試聽" : "此播放紀錄缺少有效的 YouTube 影片 ID，無法網頁試聽");
        pBrw.setAttribute("data-tooltip-align", "end");
        if (canAct) pBrw.addEventListener("click", () => previewInBrowser(h));

        const pSpk = attachTip(setBtn(Object.assign(el("button", "btn btn-sm btn-icon btn-icon-only"), { type: "button", disabled: !canAct }), "broadcast", ""), canAct ? "機上播放（投放音箱）" : "此播放紀錄缺少有效的 YouTube 影片 ID，無法投放音箱");
        pSpk.setAttribute("data-tooltip-align", "end");
        if (canAct) {
          pSpk.addEventListener("click", () => runBusy(pSpk, null, async () => {
            try {
              await speakerPlay({ tracks: [historyItemToTrack(h)], index: 0, playlist_title: "播放紀錄" });
            } finally {
              setBtn(pSpk, "broadcast", "");
              attachTip(pSpk, "機上播放（投放音箱）");
            }
          }));
        }

        const addPlBtn = attachTip(setBtn(Object.assign(el("button", "btn btn-sm btn-primary btn-icon btn-icon-only"), { type: "button", disabled: !canAct }), "plus", ""), canAct ? addTooltip : "此播放紀錄缺少有效的 YouTube 影片 ID，無法加到播放清單");
        addPlBtn.setAttribute("data-tooltip-align", "end");
        if (canAct) addPlBtn.addEventListener("click", () => addHistoryTrackToPlaylist(h, addPlBtn, newInp, addTooltip));

        acts.appendChild(pBrw);
        acts.appendChild(pSpk);
        acts.appendChild(addPlBtn);
        top.appendChild(acts);
        row.appendChild(top);
        histBody.appendChild(row);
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
    if (resolveActiveDevid()) refreshSpeakerPlayback(resolveActiveDevid());
    renderDiscovery();
    loadHistory();
    return {
      reloadPlaylists,
      onDeviceChange: (devid) => refreshSpeakerPlayback(devid || resolveActiveDevid()),
      onPrefsLoaded: () => {},
    };
  };
})();
