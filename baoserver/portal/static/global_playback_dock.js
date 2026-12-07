/* Global Sticky Top Playback Dock (#global-playback-dock): transport, volume, TTS & queue drawer. */
(function () {
  const SVG_NS = "http://www.w3.org/2000/svg";
  const STORAGE_DEV = "baoserver.portal.dock.devid.v1";
  const MODE_LABELS = { sequential: "順序", repeat_all: "全循環", repeat_one: "單曲", shuffle: "隨機" };
  const MODE_ORDER = ["sequential", "repeat_all", "repeat_one", "shuffle"];
  const INTERRUPT_LABELS = {
    wakeup: "語音喚醒中",
    alarm_local: "鬧鐘響鈴中",
    alarm_nag: "催促鬧鐘中",
    tts_broadcast: "語音廣播中",
    mcp_voice: "語音助理通話中",
  };
  const clampVol = (v) => Math.max(0, Math.min(10, Math.round(Number(v) || 0)));
  const getMediaState = (snap) => String((snap && (snap.media_state || snap.play_state)) || "idle").toLowerCase();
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
    if (ms === "error") {
      const ec = snap && snap.error_code ? `（${snap.error_code}）` : "";
      return `錯誤${ec} · `;
    }
    return "";
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function svgIcon(paths, size = 15) {
    const svg = document.createElementNS(SVG_NS, "svg");
    for (const [k, v] of [["viewBox", "0 0 24 24"], ["width", size], ["height", size], ["fill", "none"], ["stroke", "currentColor"], ["stroke-width", "2.1"], ["stroke-linecap", "round"], ["stroke-linejoin", "round"], ["aria-hidden", "true"]]) svg.setAttribute(k, String(v));
    for (const d of paths) { const p = document.createElementNS(SVG_NS, "path"); p.setAttribute("d", d); svg.appendChild(p); }
    return svg;
  }

  globalThis.initGlobalPlaybackDock = function initGlobalPlaybackDock(deps) {
    const host = document.getElementById("global-playback-dock");
    if (!host) return null;
    const common = globalThis.BaoPortalCommon || {};
    const callApi = (deps && deps.apiJson) || common.apiJson;
    const showBanner = (deps && deps.setBanner) || common.setBanner || (() => {});
    const runBusy = (deps && deps.withButtonBusy) || common.withButtonBusy || (async (_b, _l, fn) => fn());
    const fmtMqttErr = (deps && deps.formatMqttError) || common.formatMqttError || ((e, o) => (e && e.message) || (o && o.fallback) || "操作失敗");
    const entitled = host.getAttribute("data-ytlite-entitled") === "1";

    let devices = [], activeDevid = "", expanded = false, playlistsCache = [], browserQueue = [], browserIndex = -1, currentPreview = null, evtSrc = null, volTimer = null, volSeq = 0;
    let speakerSnap = { play_state: "stopped", media_state: "idle", play_mode: "sequential", tracks: [] };
    const volMap = new Map(), micMap = new Map(), btMap = new Map(), seqMap = new Map(), bootMap = new Map(), mqttMap = new Map();

    host.replaceChildren();
    const compactRow = el("div", "dock-compact-row");
    const devSel = Object.assign(el("select", "dock-device-select"), { id: "dock-device-select" });
    devSel.setAttribute("aria-label", "目前控制音箱");
    devSel.appendChild(new Option("載入中…", ""));

    const summaryWrap = el("div", "dock-summary");
    const trackTitleEl = Object.assign(el("div", "dock-track-title", "尚未播放"), { id: "dock-now-playing" });
    const voiceBadge = Object.assign(el("span", "badge badge-agent hidden", ""), { id: "dock-voice-agent-badge", hidden: true });
    const btBadge = Object.assign(el("span", "badge badge-warn hidden", "BT"), { id: "dock-bt-badge", hidden: true, title: "藍牙音訊輸出中（本機喇叭可能無聲）" });
    summaryWrap.appendChild(trackTitleEl);
    summaryWrap.appendChild(voiceBadge);
    summaryWrap.appendChild(btBadge);

    const ic = () => globalThis.BaoPortalIcons || null;
    const setBtn = (btn, iconName, lbl, sz = 15) => {
      const api = ic();
      if (api && typeof api.setIconButton === "function") return api.setIconButton(btn, iconName, lbl, sz);
      btn.textContent = lbl || ""; return btn;
    };
    const mkIconBtn = (id, title, paths, extraCls = "") => {
      const b = Object.assign(el("button", `btn btn-sm btn-icon dock-btn ${extraCls}`.trim()), { id, type: "button" });
      b.setAttribute("aria-label", title);
      b.setAttribute("data-tooltip", title);
      if (paths) b.appendChild(svgIcon(paths));
      return b;
    };
    const prevBtn = mkIconBtn("dock-prev-btn", "上一首", ["M19 20L9 12l10-8v16z", "M5 19V5"]);
    const playBtn = mkIconBtn("dock-play-btn", "播放 / 暫停", null, "btn-primary");
    const nextBtn = mkIconBtn("dock-next-btn", "下一首", ["M5 4l10 8-10 8V4z", "M19 5v14"]);
    const volDeskWrap = el("div", "dock-vol-desktop");
    const volSliderTop = Object.assign(el("input", "vol-slider dock-vol-slider"), { id: "dock-vol-slider-top", type: "range", min: "0", max: "10", step: "1", value: "5" });
    volSliderTop.setAttribute("aria-label", "音量");
    const volReadoutTop = Object.assign(el("span", "vol-readout dock-vol-readout", "--"), { id: "dock-vol-readout-top" });
    volDeskWrap.appendChild(volSliderTop); volDeskWrap.appendChild(volReadoutTop);
    const muteBtn = mkIconBtn("dock-mute-btn", "麥克風靜音", null);
    const expandBtn = Object.assign(el("button", "btn btn-sm dock-expand-btn"), { id: "dock-expand-btn", type: "button", title: "展開更多控制" });
    expandBtn.setAttribute("aria-expanded", "false");
    expandBtn.setAttribute("aria-controls", "dock-expanded-panel");
    const expandLbl = el("span", "dock-expand-label", "展開");
    expandBtn.appendChild(expandLbl); expandBtn.appendChild(svgIcon(["M6 9l6 6 6-6"], 14));

    const actionsWrap = el("div", "dock-actions");
    for (const n of [prevBtn, playBtn, nextBtn, volDeskWrap, muteBtn, expandBtn]) actionsWrap.appendChild(n);
    compactRow.appendChild(devSel); compactRow.appendChild(summaryWrap); compactRow.appendChild(actionsWrap);

    const expPanel = Object.assign(el("div", "dock-expanded-panel hidden"), { id: "dock-expanded-panel", hidden: true });
    const dockStatus = Object.assign(el("div", "status-banner hidden"), { id: "dock-status" });
    dockStatus.setAttribute("role", "status"); dockStatus.setAttribute("aria-live", "polite");
    expPanel.appendChild(dockStatus);

    const brwWrap = Object.assign(el("div", "omni-browser-player hidden"), { id: "dock-browser-audio-wrap", hidden: true });
    const brwTitle = el("div", "omni-preview-title", "");
    const brwAudio = Object.assign(el("audio"), { id: "dock-browser-audio", controls: true, preload: "metadata" });
    const brwCastBtn = setBtn(Object.assign(el("button", "btn btn-sm btn-primary"), { id: "dock-browser-cast-btn", type: "button" }), "broadcast", "投放到音箱");
    const brwStopBtn = setBtn(Object.assign(el("button", "btn btn-sm"), { type: "button" }), "stop", "停止");
    const brwActs = el("div", "actions");
    brwActs.appendChild(brwAudio); if (entitled) brwActs.appendChild(brwCastBtn); brwActs.appendChild(brwStopBtn);
    brwWrap.appendChild(brwTitle); brwWrap.appendChild(brwActs); expPanel.appendChild(brwWrap);

    const volPanel = Object.assign(el("div", "dock-sub-card vol-control-row"), { id: "dock-volume-panel" });
    const volDownBtn = Object.assign(el("button", "btn btn-icon vol-arrow-btn", "−"), { id: "dock-vol-down-btn", type: "button", title: "降低音量" });
    volDownBtn.setAttribute("aria-label", "降低音量");
    const volSliderExp = Object.assign(el("input", "vol-slider"), { id: "dock-vol-slider", type: "range", min: "0", max: "10", step: "1", value: "5" });
    volSliderExp.setAttribute("aria-label", "音箱音量控制");
    const volUpBtn = Object.assign(el("button", "btn btn-icon vol-arrow-btn", "+"), { id: "dock-vol-up-btn", type: "button", title: "提高音量" });
    volUpBtn.setAttribute("aria-label", "提高音量");
    const volReadoutExp = Object.assign(el("span", "vol-readout", "--"), { id: "dock-vol-readout" });
    const expMuteBtn = Object.assign(el("button", "btn btn-sm", "靜音"), { id: "dock-exp-mute-btn", type: "button" });
    for (const n of [volDownBtn, volSliderExp, volUpBtn, volReadoutExp, expMuteBtn]) volPanel.appendChild(n);
    expPanel.appendChild(volPanel);

    let modeBtn = null, alarmBtn = null, clearQBtn = null, plSelect = null, plCastBtn = null, qListEl = null;
    if (entitled) {
      const qPanel = Object.assign(el("div", "dock-sub-card"), { id: "dock-queue-panel" });
      const qHead = el("div", "dock-queue-head"); qHead.appendChild(el("strong", null, "佇列與歌單快選"));
      const qActs = el("div", "actions");
      modeBtn = Object.assign(el("button", "btn btn-sm", "順序"), { id: "dock-mode-btn", type: "button" });
      alarmBtn = setBtn(Object.assign(el("button", "btn btn-sm"), { id: "dock-alarm-btn", type: "button" }), "alarm", "設為鬧鐘");
      clearQBtn = setBtn(Object.assign(el("button", "btn btn-sm btn-danger"), { id: "dock-clear-queue-btn", type: "button" }), "trash", "清空佇列");
      for (const b of [modeBtn, alarmBtn, clearQBtn]) qActs.appendChild(b);
      qHead.appendChild(qActs);
      const castRow = el("div", "dock-cast-row");
      plSelect = Object.assign(el("select"), { id: "dock-playlist-select" });
      plSelect.setAttribute("aria-label", "選擇播放清單快選");
      plSelect.appendChild(new Option("選擇播放清單一鍵投放…", ""));
      plCastBtn = setBtn(Object.assign(el("button", "btn btn-sm btn-primary"), { id: "dock-playlist-cast-btn", type: "button" }), "play", "投放歌單");
      castRow.appendChild(plSelect); castRow.appendChild(plCastBtn);
      qListEl = Object.assign(el("div", "dock-queue-list"), { id: "dock-queue-list" });
      qPanel.appendChild(qHead); qPanel.appendChild(castRow); qPanel.appendChild(qListEl); expPanel.appendChild(qPanel);
    }

    const ttsForm = Object.assign(el("form", "dock-sub-card tts-broadcast-row"), { id: "dock-tts-form" });
    const ttsInp = Object.assign(el("input", "tts-broadcast-input"), { id: "dock-tts-input", type: "text", maxLength: 200, placeholder: "文字廣播（例如：吃晚餐囉）" });
    ttsInp.setAttribute("aria-label", "文字廣播內容");
    const ttsBtn = setBtn(Object.assign(el("button", "btn btn-sm btn-primary"), { id: "dock-tts-btn", type: "submit" }), "broadcast", "文字廣播");
    ttsForm.appendChild(ttsInp); ttsForm.appendChild(ttsBtn); expPanel.appendChild(ttsForm);
    host.appendChild(compactRow); host.appendChild(expPanel);

    function setExpanded(nextOpen) {
      expanded = Boolean(nextOpen);
      expandBtn.setAttribute("aria-expanded", String(expanded));
      expandLbl.textContent = expanded ? "收摺" : "展開";
      expPanel.hidden = !expanded; expPanel.classList.toggle("hidden", !expanded);
    }

    function syncPlayUi() {
      const playing = getMediaState(speakerSnap) === "playing";
      playBtn.replaceChildren(svgIcon(playing ? ["M7 4h4v16H7z", "M13 4h4v16h-4z"] : ["M6 4l14 8-14 8V4z"]));
      playBtn.setAttribute("aria-label", playing ? "暫停播放" : "播放或繼續");
      playBtn.title = playing ? "暫停播放" : "播放或繼續";
    }

    function syncVolUi(v) {
      if (v === null || v === undefined || !Number.isFinite(Number(v))) {
        volSliderTop.value = "5"; volSliderExp.value = "5";
        volReadoutTop.textContent = "--"; volReadoutExp.textContent = "--";
        return;
      }
      const n = clampVol(v);
      volSliderTop.value = String(n); volSliderExp.value = String(n);
      volReadoutTop.textContent = `${n * 10}%`; volReadoutExp.textContent = `${n * 10}%`;
    }

    function syncBtUi(connected) {
      const bt = Boolean(connected);
      btBadge.className = bt ? "badge badge-warn" : "badge badge-warn hidden";
      btBadge.hidden = !bt;
    }

    function syncMuteUi(muted) {
      const m = Boolean(muted);
      muteBtn.replaceChildren(svgIcon(m ? ["M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 5.84 1", "M19 10v2a7 7 0 0 1-11.9 4.95", "M12 19v3", "M2 2l20 20"] : ["M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z", "M19 10v2a7 7 0 0 1-14 0v-2", "M12 19v3"]));
      muteBtn.className = m ? "btn btn-sm btn-danger btn-icon dock-btn" : "btn btn-sm btn-icon dock-btn";
      muteBtn.setAttribute("aria-pressed", String(m));
      muteBtn.setAttribute("aria-label", m ? "解除靜音" : "麥克風靜音");
      muteBtn.setAttribute("data-tooltip", m ? "解除靜音" : "麥克風靜音");
      setBtn(expMuteBtn, m ? "unmute" : "mute", m ? "解靜音" : "麥克風靜音");
      expMuteBtn.className = m ? "btn btn-sm btn-danger" : "btn btn-sm";
    }

    function shouldApplyState(devid, seqRaw, bootIdRaw) {
      if (seqRaw === undefined || seqRaw === null) return true;
      const seq = Number(seqRaw);
      if (!Number.isFinite(seq) || seq < 0) return true;
      const dev = devid || activeDevid || "_default";
      const bootId = bootIdRaw ? String(bootIdRaw) : "";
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

    function renderSnapshotDOM(snap) {
      speakerSnap = snap || { play_state: "stopped", media_state: "idle", play_mode: "sequential", tracks: [] };
      const cur = speakerSnap.current_track || null;
      const ms = getMediaState(speakerSnap);
      const statusPfx = getStatusPrefix(speakerSnap);
      if (!activeDevid) {
        trackTitleEl.textContent = "尚未配對音箱";
      } else if (cur) {
        trackTitleEl.textContent = `${statusPfx}${String(cur.title || "")}`;
      } else if (ms === "playing") {
        trackTitleEl.textContent = "播放中 · 正在播放";
      } else if (ms === "interrupted" || ms === "error") {
        trackTitleEl.textContent = `${statusPfx}${ms === "error" ? "播放失敗" : "插播中"}`;
      } else if (ms === "paused") {
        trackTitleEl.textContent = "已暫停 · 尚未播放";
      } else if (ms === "stopped") {
        trackTitleEl.textContent = "已停止 · 尚未播放";
      } else {
        trackTitleEl.textContent = "尚未播放";
      }
      const vb = Boolean(speakerSnap.voice_agent_bound);
      voiceBadge.textContent = vb ? `MCP (${String(speakerSnap.voice_agent_name || "").trim() || "代理"})` : "";
      voiceBadge.className = vb ? "badge badge-agent" : "badge badge-agent hidden"; voiceBadge.hidden = !vb;
      syncPlayUi();
      if (!entitled || !qListEl) return;
      modeBtn.textContent = MODE_LABELS[speakerSnap.play_mode || "sequential"] || "順序";
      alarmBtn.disabled = !cur;
      const tracks = Array.isArray(speakerSnap.tracks) ? speakerSnap.tracks : [];
      clearQBtn.disabled = !tracks.length; qListEl.replaceChildren();
      if (!tracks.length) { qListEl.appendChild(el("p", "muted", "音箱佇列目前為空，可選擇播放清單快速投放。")); return; }
      const rowPrefix = statusPfx || "目前 · ";
      for (const tr of tracks) {
        const row = el("div", "cred-item"); row.appendChild(el("span", null, `${tr.is_current ? rowPrefix : `${tr.index + 1}. `}${tr.title}`));
        const acts = el("div", "actions");
        const isLivePlaying = Boolean(tr.is_current) && ms === "playing";
        const jBtn = Object.assign(el("button", "btn btn-sm", isLivePlaying ? "播放中" : "播放"), { type: "button", disabled: isLivePlaying });
        jBtn.addEventListener("click", () => runPlayback("jump", { index: tr.index }));
        const rBtn = Object.assign(el("button", "btn btn-sm btn-danger", "移除"), { type: "button" });
        rBtn.addEventListener("click", () => runPlayback("queue", { action: "remove", index: tr.index }));
        acts.appendChild(jBtn); acts.appendChild(rBtn); row.appendChild(acts); qListEl.appendChild(row);
      }
    }

    function applyEnvelope(input, fallbackDevid = "") {
      if (!input) {
        renderSnapshotDOM(null);
        return false;
      }
      const hasPbObj = Boolean(input && typeof input === "object" && input.playback && typeof input.playback === "object");
      const snap = hasPbObj ? input.playback : input;
      const dev = String((input && input.devid) || (snap && snap.devid) || fallbackDevid || activeDevid || "");
      if (activeDevid && dev && dev !== activeDevid) return false;
      const seqRaw = input && input.state_seq !== undefined ? input.state_seq : (snap && snap.state_seq);
      const bootRaw = (input && input.server_boot_id) || (snap && snap.server_boot_id) || "";
      if (!shouldApplyState(dev, seqRaw, bootRaw)) return false;
      if (input && input.mqtt && dev) {
        mqttMap.set(dev, input.mqtt);
        if (input.mqtt.volume !== undefined && input.mqtt.volume !== null) {
          const v = clampVol(input.mqtt.volume);
          volMap.set(dev, v);
          if (volTimer === null) syncVolUi(v);
        }
        if (Object.prototype.hasOwnProperty.call(input.mqtt, "mic_muted")) {
          const muted = Boolean(input.mqtt.mic_muted);
          micMap.set(dev, muted);
          syncMuteUi(muted);
        }
        if (Object.prototype.hasOwnProperty.call(input.mqtt, "bluetooth_connected")) {
          const bt = Boolean(input.mqtt.bluetooth_connected);
          btMap.set(dev, bt);
          syncBtUi(bt);
        }
      }
      renderSnapshotDOM(snap);
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof globalThis.CustomEvent === "function") {
        window.dispatchEvent(new globalThis.CustomEvent("bao:device-telemetry", { detail: { devid: dev, mqtt: (input && input.mqtt) || null, active_nags: input && input.active_nags, playback: snap, server_boot_id: bootRaw } }));
      }
      return true;
    }

    function renderSnapshot(snap, bootId = "") {
      if (!snap) return applyEnvelope(null);
      return applyEnvelope(bootId ? { devid: snap.devid || activeDevid, server_boot_id: bootId, state_seq: snap.state_seq, playback: snap } : snap);
    }

    async function sendMqtt(cmd, extra, opts = {}) {
      if (!activeDevid) return null;
      const expectedDev = opts.expectedDevid || activeDevid;
      showBanner(dockStatus, "");
      try {
        const res = await callApi(`/api/portal/devices/${encodeURIComponent(expectedDev)}/mqtt/control`, { method: "POST", body: JSON.stringify({ command: cmd, ...(extra || {}) }) });
        const freshVolSeq = opts.volReqSeq === undefined || (opts.volReqSeq === volSeq && activeDevid === expectedDev);
        if (freshVolSeq && activeDevid === expectedDev && res && res.volume !== undefined && res.volume !== null) {
          volMap.set(expectedDev, clampVol(res.volume));
          syncVolUi(res.volume);
        }
        if (activeDevid === expectedDev && res && Object.prototype.hasOwnProperty.call(res, "mic_muted")) {
          micMap.set(expectedDev, Boolean(res.mic_muted));
          syncMuteUi(res.mic_muted);
        }
        const resPb = (res && res.playback) || (res && res.delivery && res.delivery.playback);
        if (resPb) applyEnvelope({ devid: expectedDev, server_boot_id: (res && res.server_boot_id) || (res && res.delivery && res.delivery.server_boot_id) || "", playback: resPb }, expectedDev);
        return res;
      } catch (err) { showBanner(dockStatus, fmtMqttErr(err, { context: "control", fallback: `指令 ${cmd} 失敗` }), true); if (!expanded) setExpanded(true); return null; }
    }

    async function runPlayback(action, body) {
      if (!activeDevid || !entitled) return null;
      const expectedDev = activeDevid;
      showBanner(dockStatus, "");
      try {
        const res = await callApi(`/api/portal/devices/${encodeURIComponent(expectedDev)}/playback/${action}`, { method: "POST", body: JSON.stringify(body || {}) });
        if (res && res.playback) applyEnvelope(res, expectedDev);
        return res;
      } catch (err) { showBanner(dockStatus, (err && err.message) || "播放控制失敗", true); if (!expanded) setExpanded(true); return null; }
    }

    async function transport(kind) {
      if (!activeDevid) return;
      const hasQ = entitled && Array.isArray(speakerSnap.tracks) && speakerSnap.tracks.length > 0;
      if (kind === "toggle") {
        const playing = getMediaState(speakerSnap) === "playing";
        return hasQ ? runPlayback(playing ? "pause" : "resume", {}) : sendMqtt(playing ? "pause" : "play");
      }
      return hasQ ? runPlayback(kind, {}) : sendMqtt(kind);
    }

    function queueVolCommit(val) {
      const devAtStart = activeDevid;
      const v = clampVol(val); syncVolUi(v);
      if (volTimer) clearTimeout(volTimer);
      const mySeq = ++volSeq;
      volTimer = setTimeout(() => {
        volTimer = null;
        if (!devAtStart || devAtStart !== activeDevid || mySeq !== volSeq) return;
        sendMqtt("vol_set", { volume: v }, { volReqSeq: mySeq, expectedDevid: devAtStart });
      }, 160);
    }

    function playBrowserTrack(track, queueList = null, index = 0) {
      if (!track || !track.video_id) return;
      currentPreview = track; browserQueue = Array.isArray(queueList) && queueList.length ? queueList : [track];
      browserIndex = Math.max(0, Math.min(index, browserQueue.length - 1));
      brwTitle.textContent = `試聽：${track.title || track.video_id}`;
      brwWrap.hidden = false; brwWrap.classList.remove("hidden"); setExpanded(true);
      brwAudio.src = `/api/portal/media/preview/${encodeURIComponent(track.video_id)}.m4a`;
      if (typeof brwAudio.play === "function") brwAudio.play().catch(() => {});
    }

    async function loadPlaylists() {
      if (!entitled || !plSelect) return;
      try {
        const res = await callApi("/api/portal/playlists");
        playlistsCache = Array.isArray(res && res.playlists) ? res.playlists : [];
        const prev = plSelect.value; plSelect.replaceChildren(new Option("選擇播放清單一鍵投放…", ""));
        for (const pl of playlistsCache) plSelect.appendChild(new Option(`${pl.name}（${pl.item_count || 0}）`, pl.playlist_id));
        if (prev) plSelect.value = prev;
      } catch {}
    }

    async function bindDevice(devid, initialDet = null) {
      if (volTimer) { clearTimeout(volTimer); volTimer = null; }
      volSeq += 1;
      activeDevid = devid || "";
      if (activeDevid && devSel.value !== activeDevid && Array.from(devSel.options).some((o) => o.value === activeDevid)) devSel.value = activeDevid;
      try { if (typeof window !== "undefined" && window.localStorage && activeDevid) window.localStorage.setItem(STORAGE_DEV, activeDevid); } catch {}
      if (evtSrc && typeof evtSrc.close === "function") evtSrc.close();
      evtSrc = null;
      for (const b of [prevBtn, playBtn, nextBtn, muteBtn, ttsInp, ttsBtn, volSliderTop, volSliderExp, volDownBtn, volUpBtn, expMuteBtn]) b.disabled = !activeDevid;
      if (!activeDevid) { renderSnapshotDOM(null); return; }
      if (initialDet && initialDet.playback) applyEnvelope(initialDet, activeDevid);
      let sseReceived = false;
      if (typeof globalThis.EventSource === "function") {
        try {
          evtSrc = new globalThis.EventSource(`/api/portal/devices/${encodeURIComponent(activeDevid)}/playback/events`);
          evtSrc.addEventListener("snapshot", (ev) => {
            try {
              const p = JSON.parse(ev.data || "{}");
              if (p.playback) {
                sseReceived = true;
                applyEnvelope(p, activeDevid);
              }
            } catch {}
          });
        } catch {}
      }
      const [pbRes, mqRes] = await Promise.all([
        callApi(`/api/portal/devices/${encodeURIComponent(activeDevid)}/playback`).catch(() => null),
        callApi(`/api/portal/devices/${encodeURIComponent(activeDevid)}/mqtt/status`).catch(() => null),
      ]);
      if (!sseReceived && mqRes && mqRes.mqtt && activeDevid === devid) {
        if (mqRes.mqtt.volume !== undefined && mqRes.mqtt.volume !== null) volMap.set(activeDevid, clampVol(mqRes.mqtt.volume));
        if (Object.prototype.hasOwnProperty.call(mqRes.mqtt, "mic_muted")) micMap.set(activeDevid, Boolean(mqRes.mqtt.mic_muted));
        if (Object.prototype.hasOwnProperty.call(mqRes.mqtt, "bluetooth_connected")) btMap.set(activeDevid, Boolean(mqRes.mqtt.bluetooth_connected));
      }
      if (activeDevid === devid) {
        if (volTimer === null) syncVolUi(volMap.has(activeDevid) ? volMap.get(activeDevid) : null);
        syncMuteUi(Boolean(micMap.get(activeDevid)));
        syncBtUi(Boolean(btMap.get(activeDevid)));
        if (pbRes && pbRes.playback) applyEnvelope(pbRes, activeDevid);
        else if (!initialDet && !sseReceived) renderSnapshotDOM(null);
      }
    }

    expandBtn.addEventListener("click", () => setExpanded(!expanded));
    prevBtn.addEventListener("click", () => transport("prev")); playBtn.addEventListener("click", () => transport("toggle")); nextBtn.addEventListener("click", () => transport("next"));
    const onMute = () => sendMqtt(micMap.get(activeDevid) ? "mic_unmute" : "mic_mute");
    muteBtn.addEventListener("click", onMute); expMuteBtn.addEventListener("click", onMute);
    volSliderTop.addEventListener("input", () => queueVolCommit(volSliderTop.value)); volSliderExp.addEventListener("input", () => queueVolCommit(volSliderExp.value));
    volDownBtn.addEventListener("click", () => {
      if (volTimer) { clearTimeout(volTimer); volTimer = null; }
      const s = ++volSeq;
      return sendMqtt("vol_down", { delta: 1 }, { volReqSeq: s, expectedDevid: activeDevid });
    });
    volUpBtn.addEventListener("click", () => {
      if (volTimer) { clearTimeout(volTimer); volTimer = null; }
      const s = ++volSeq;
      return sendMqtt("vol_up", { delta: 1 }, { volReqSeq: s, expectedDevid: activeDevid });
    });
    brwStopBtn.addEventListener("click", () => { if (typeof brwAudio.pause === "function") brwAudio.pause(); currentPreview = null; brwWrap.hidden = true; brwWrap.classList.add("hidden"); });
    brwCastBtn.addEventListener("click", () => runBusy(brwCastBtn, "投放中…", () => currentPreview && runPlayback("play", { tracks: browserQueue.length ? browserQueue : [currentPreview], index: browserIndex })));
    ttsForm.addEventListener("submit", async (ev) => {
      ev.preventDefault(); const text = String(ttsInp.value || "").trim();
      if (!text || !activeDevid) return;
      const res = await runBusy(ttsBtn, "送出中…", () => sendMqtt("tts_broadcast", { text }));
      if (res) { ttsInp.value = ""; showBanner(dockStatus, "已推播文字廣播至音箱。"); }
    });
    if (entitled) {
      modeBtn.addEventListener("click", () => runPlayback("mode", { play_mode: MODE_ORDER[(MODE_ORDER.indexOf(speakerSnap.play_mode || "sequential") + 1) % MODE_ORDER.length] }));
      plCastBtn.addEventListener("click", () => runBusy(plCastBtn, "投放中…", () => plSelect.value && runPlayback("play", { playlist_id: plSelect.value, index: 0 })));
      clearQBtn.addEventListener("click", () => runPlayback("queue", { action: "clear" }));
      alarmBtn.addEventListener("click", () => runBusy(alarmBtn, "設定中…", async () => {
        const cur = speakerSnap.current_track; if (!cur || !cur.video_id) return;
        await callApi(`/api/portal/devices/${encodeURIComponent(activeDevid)}/playback/set-alarm`, { method: "POST", body: JSON.stringify({ video_id: cur.video_id, title: cur.title, time_hhmm: "07:30", label: String(cur.title || "").slice(0, 32) }) });
        showBanner(dockStatus, `已將「${cur.title}」設為鬧鐘鈴聲（07:30）。`);
      }));
    }
    devSel.addEventListener("change", () => {
      bindDevice(devSel.value);
      for (const id of ["studio-device-select", "device-select"]) {
        const p = document.getElementById(id);
        if (p && p.value !== devSel.value && Array.from(p.options).some((o) => o.value === devSel.value)) { p.value = devSel.value; p.dispatchEvent(new Event("change")); }
      }
    });
    host.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && expanded) { setExpanded(false); expandBtn.focus(); } });
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("bao:playback-updated", (ev) => {
        const det = (ev && ev.detail) || {};
        if (det.devid && det.devid !== activeDevid) bindDevice(det.devid, det);
        else if (det.playback) applyEnvelope(det);
        loadPlaylists();
      });
    }
    (async () => {
      try { const res = await callApi("/api/portal/devices"); devices = Array.isArray(res && res.devices) ? res.devices : []; } catch { devices = []; }
      devSel.replaceChildren(); if (!devices.length) devSel.appendChild(new Option("無已綁定音箱", ""));
      for (const d of devices) devSel.appendChild(new Option(d.nickname || d.devid, d.devid));
      const pageSel = document.getElementById("studio-device-select") || document.getElementById("device-select");
      let saved = ""; try { saved = (typeof window !== "undefined" && window.localStorage && window.localStorage.getItem(STORAGE_DEV)) || ""; } catch {}
      await bindDevice((pageSel && pageSel.value) || (devices.some((d) => d.devid === saved) ? saved : (devices[0] && devices[0].devid) || ""));
      if (entitled) await loadPlaylists();
    })();
    const api = { bindDevice, playBrowserTrack, renderSnapshot, applyEnvelope, loadPlaylists, setExpanded, getCurrentTrack: () => currentPreview || speakerSnap.current_track };
    globalThis.BaoGlobalDock = api; globalThis.BaoStickyPlayer = api;
    return api;
  };
})();
