/* Global Sticky Top Header & Slim Single-Row Playback Dock (#dock-dev-select, #dock-tts-form, #global-playback-dock). */
(function () {
  const SVG_NS = "http://www.w3.org/2000/svg";
  const STORAGE_DEV = "baoserver.portal.dock.devid.v1";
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
    for (const [k, v] of [["viewBox", "0 0 24 24"], ["width", size], ["height", size], ["fill", "none"], ["stroke", "currentColor"], ["stroke-width", "2.1"], ["stroke-linecap", "round"], ["stroke-linejoin", "round"], ["aria-hidden", "true"]]) {
      svg.setAttribute(k, String(v));
    }
    for (const d of paths) {
      const p = document.createElementNS(SVG_NS, "path");
      p.setAttribute("d", d);
      svg.appendChild(p);
    }
    return svg;
  }

  function readUrlDevid() {
    try {
      if (typeof window === "undefined" || !window.location || !window.location.search) return "";
      const params = new URLSearchParams(window.location.search);
      return String(params.get("devid") || "").trim();
    } catch {
      return "";
    }
  }

  function syncUrlDevidIfPresent(devid) {
    try {
      if (typeof window === "undefined" || !window.location || !window.history || typeof window.history.replaceState !== "function") return;
      const params = new URLSearchParams(window.location.search || "");
      if (!params.has("devid") || !devid) return;
      params.set("devid", devid);
      const next = `${window.location.pathname || ""}?${params.toString()}${window.location.hash || ""}`;
      window.history.replaceState(null, "", next);
    } catch {}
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

    let devices = [], activeDevid = "", browserQueue = [], browserIndex = -1, currentPreview = null, evtSrc = null, volTimer = null, volSeq = 0;
    let speakerSnap = { play_state: "stopped", media_state: "idle", play_mode: "sequential", tracks: [] };
    const volMap = new Map(), micMap = new Map(), btMap = new Map(), seqMap = new Map(), bootMap = new Map(), mqttMap = new Map(), inFlightVolMap = new Map();
    const hasInFlightVol = (d) => Boolean(d && (inFlightVolMap.get(d) || 0) > 0);
    const incInFlightVol = (d) => { if (d) inFlightVolMap.set(d, (inFlightVolMap.get(d) || 0) + 1); };
    const decInFlightVol = (d) => {
      if (!d) return;
      const n = (inFlightVolMap.get(d) || 0) - 1;
      if (n > 0) inFlightVolMap.set(d, n);
      else inFlightVolMap.delete(d);
    };

    const ic = () => globalThis.BaoPortalIcons || null;
    const setBtn = (btn, iconName, lbl, sz = 15) => {
      const api = ic();
      if (api && typeof api.setIconButton === "function") return api.setIconButton(btn, iconName, lbl, sz);
      btn.textContent = lbl || "";
      return btn;
    };
    const mkIconBtn = (id, title, paths, extraCls = "") => {
      const b = Object.assign(el("button", `btn btn-sm btn-icon dock-btn ${extraCls}`.trim()), { id, type: "button" });
      b.setAttribute("aria-label", title);
      b.setAttribute("data-tooltip", title);
      if (paths) b.appendChild(svgIcon(paths));
      return b;
    };

    const mkOpt = (t, v) => Object.assign(el("option", null, t), { value: v });
    // Row 1 controls rendered in .portal-topbar (with safe fallback nodes if mounted in isolation)
    const devSel = document.getElementById("dock-dev-select") || Object.assign(el("select", "dock-device-select"), { id: "dock-dev-select" });
    if (!devSel.options || devSel.options.length === 0) {
      devSel.setAttribute("aria-label", "目前控制音箱");
      devSel.appendChild(mkOpt("載入中…", ""));
    }
    let ttsForm = document.getElementById("dock-tts-form");
    let ttsInp = document.getElementById("dock-tts-input");
    let ttsBtn = document.getElementById("dock-tts-send");
    if (!ttsForm || !ttsInp || !ttsBtn) {
      ttsForm = Object.assign(el("form", "topbar-tts-form tts-broadcast-row"), { id: "dock-tts-form" });
      ttsInp = Object.assign(el("input", "tts-broadcast-input"), { id: "dock-tts-input", type: "text", maxLength: 200, placeholder: "文字廣播（例如：吃晚餐囉）" });
      ttsInp.setAttribute("aria-label", "文字廣播內容");
      ttsBtn = setBtn(Object.assign(el("button", "btn btn-sm btn-primary topbar-tts-btn"), { id: "dock-tts-send", type: "submit" }), "broadcast", "文字廣播");
      ttsForm.appendChild(ttsInp);
      ttsForm.appendChild(ttsBtn);
    }

    // Row 2 slim single-row playback bar inside #global-playback-dock
    host.replaceChildren();
    const compactRow = el("div", "dock-compact-row");
    const summaryWrap = el("div", "dock-summary");
    const trackTitleEl = Object.assign(el("div", "dock-track-title", "尚未播放"), { id: "dock-now-playing" });
    const voiceBadge = Object.assign(el("span", "badge badge-agent hidden", ""), { id: "dock-voice-agent-badge", hidden: true });
    const btBadge = Object.assign(el("span", "badge badge-warn hidden", "BT"), { id: "dock-bt-badge", hidden: true, title: "藍牙音訊輸出中（本機喇叭可能無聲）" });
    summaryWrap.appendChild(trackTitleEl);
    summaryWrap.appendChild(voiceBadge);
    summaryWrap.appendChild(btBadge);

    const prevBtn = mkIconBtn("dock-prev-btn", "上一首", ["M19 20L9 12l10-8v16z", "M5 19V5"]);
    const playBtn = mkIconBtn("dock-play-btn", "播放 / 暫停", null, "btn-primary");
    const nextBtn = mkIconBtn("dock-next-btn", "下一首", ["M5 4l10 8-10 8V4z", "M19 5v14"]);
    const volCtrlWrap = el("div", "dock-vol-ctrl");
    const volSliderTop = Object.assign(el("input", "vol-slider dock-vol-slider"), { id: "dock-vol-slider-top", type: "range", min: "0", max: "10", step: "1", value: "5" });
    volSliderTop.setAttribute("aria-label", "音量");
    const volReadoutTop = Object.assign(el("span", "vol-readout dock-vol-readout", "--"), { id: "dock-vol-readout-top" });
    volCtrlWrap.appendChild(volSliderTop);
    volCtrlWrap.appendChild(volReadoutTop);
    const muteBtn = mkIconBtn("dock-mute-btn", "麥克風靜音", null);

    const actionsWrap = el("div", "dock-actions");
    for (const n of [prevBtn, playBtn, nextBtn, volCtrlWrap, muteBtn]) actionsWrap.appendChild(n);
    compactRow.appendChild(summaryWrap);
    compactRow.appendChild(actionsWrap);

    const dockStatus = Object.assign(el("div", "status-banner dock-status-strip hidden"), { id: "dock-status", hidden: true });
    dockStatus.setAttribute("role", "status");
    dockStatus.setAttribute("aria-live", "polite");

    const brwWrap = Object.assign(el("div", "omni-browser-player dock-browser-bar hidden"), { id: "dock-browser-audio-wrap", hidden: true });
    const brwTitle = el("div", "omni-preview-title", "");
    const brwAudio = Object.assign(el("audio"), { id: "dock-browser-audio", controls: true, preload: "metadata" });
    const brwCastBtn = setBtn(Object.assign(el("button", "btn btn-sm btn-primary"), { id: "dock-browser-cast-btn", type: "button" }), "broadcast", "投放到音箱");
    const brwStopBtn = setBtn(Object.assign(el("button", "btn btn-sm"), { id: "dock-browser-stop-btn", type: "button" }), "stop", "停止");
    const brwActs = el("div", "actions");
    brwActs.appendChild(brwAudio);
    if (entitled) brwActs.appendChild(brwCastBtn);
    brwActs.appendChild(brwStopBtn);
    brwWrap.appendChild(brwTitle);
    brwWrap.appendChild(brwActs);

    host.appendChild(compactRow);
    host.appendChild(dockStatus);
    host.appendChild(brwWrap);

    function setDockBanner(msg, isErr = false) {
      dockStatus.hidden = !msg;
      showBanner(dockStatus, msg, isErr);
      if (msg) dockStatus.className = isErr ? "status-banner dock-status-strip err" : "status-banner dock-status-strip ok";
      else dockStatus.className = "status-banner dock-status-strip hidden";
    }

    function syncPlayUi() {
      const ms = getMediaState(speakerSnap);
      const playing = ms === "playing";
      const tip = playing ? "暫停播放" : (ms === "error" ? "重新播放" : "播放或繼續");
      playBtn.replaceChildren(svgIcon(playing ? ["M7 4h4v16H7z", "M13 4h4v16h-4z"] : ["M6 4l14 8-14 8V4z"]));
      playBtn.setAttribute("aria-label", tip);
      playBtn.setAttribute("data-tooltip", tip);
      if (typeof playBtn.removeAttribute === "function") playBtn.removeAttribute("title");
    }

    function syncVolUi(v) {
      if (v === null || v === undefined || !Number.isFinite(Number(v))) {
        volSliderTop.value = "5";
        volReadoutTop.textContent = "--";
        volReadoutTop.title = "目前音量未知";
        return;
      }
      const n = clampVol(v);
      volSliderTop.value = String(n);
      volReadoutTop.textContent = `${n}/10`;
      volReadoutTop.title = `目前音量 ${n} / 10`;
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
    }

    function shouldApplyState(devid, seqRaw, bootIdRaw, commitSeq = true) {
      if (seqRaw === undefined || seqRaw === null) return true;
      const seq = Number(seqRaw);
      if (!Number.isFinite(seq) || seq < 0) return true;
      const dev = devid || activeDevid || "_default";
      const bootId = bootIdRaw ? String(bootIdRaw) : "";
      const prevBoot = bootMap.get(dev) || "";
      if (bootId && prevBoot && bootId !== prevBoot) {
        if (commitSeq) {
          bootMap.set(dev, bootId);
          seqMap.set(dev, seq);
        }
        return true;
      }
      if (bootId && !prevBoot && commitSeq) bootMap.set(dev, bootId);
      const prevSeq = seqMap.has(dev) ? seqMap.get(dev) : -1;
      if (seq <= prevSeq) return false;
      if (commitSeq) seqMap.set(dev, seq);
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
      voiceBadge.className = vb ? "badge badge-agent" : "badge badge-agent hidden";
      voiceBadge.hidden = !vb;
      syncPlayUi();
    }

    function dispatchDeviceChanged(devid) {
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof globalThis.CustomEvent === "function") {
        window.dispatchEvent(new globalThis.CustomEvent("bao:device-changed", { detail: { devid: devid || "" } }));
      }
    }

    function applyEnvelope(input, fallbackDevid = "", opts = {}) {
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
      const commitSeq = opts && opts.commitSeq !== undefined ? Boolean(opts.commitSeq) : true;
      if (!shouldApplyState(dev, seqRaw, bootRaw, commitSeq)) return false;
      if (input && input.mqtt && dev) {
        mqttMap.set(dev, input.mqtt);
        if (input.mqtt.volume !== undefined && input.mqtt.volume !== null) {
          const v = clampVol(input.mqtt.volume);
          const pendingVol = dev === activeDevid && (volTimer !== null || hasInFlightVol(dev));
          if (!pendingVol) {
            volMap.set(dev, v);
            syncVolUi(v);
          }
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
      const isVolCmd = cmd === "vol_set" || cmd === "vol_up" || cmd === "vol_down";
      if (isVolCmd) incInFlightVol(expectedDev);
      setDockBanner("");
      try {
        const res = await callApi(`/api/portal/devices/${encodeURIComponent(expectedDev)}/mqtt/control`, { method: "POST", body: JSON.stringify({ command: cmd, ...(extra || {}) }) });
        const deliv = (res && res.delivery && typeof res.delivery === "object") ? res.delivery : null;
        const resVol = (res && res.volume !== undefined && res.volume !== null)
          ? res.volume
          : (deliv && deliv.volume !== undefined && deliv.volume !== null ? deliv.volume : null);
        const hasResMic = Boolean(res && Object.prototype.hasOwnProperty.call(res, "mic_muted"));
        const hasDelivMic = Boolean(deliv && Object.prototype.hasOwnProperty.call(deliv, "mic_muted"));
        const resMic = hasResMic ? res.mic_muted : (hasDelivMic ? deliv.mic_muted : undefined);
        const freshVolSeq = opts.volReqSeq === undefined || (opts.volReqSeq === volSeq && activeDevid === expectedDev);
        if (freshVolSeq && activeDevid === expectedDev && resVol !== null) {
          volMap.set(expectedDev, clampVol(resVol));
          syncVolUi(resVol);
        }
        if (activeDevid === expectedDev && resMic !== undefined) {
          micMap.set(expectedDev, Boolean(resMic));
          syncMuteUi(resMic);
        }
        const resPb = (res && res.playback) || (deliv && deliv.playback);
        const resMqtt = (res && res.mqtt) || (deliv && deliv.mqtt) || null;
        if (resPb) {
          const env = {
            devid: expectedDev,
            server_boot_id: (res && res.server_boot_id) || (deliv && deliv.server_boot_id) || "",
            playback: resPb,
          };
          if (resMqtt) env.mqtt = resMqtt;
          applyEnvelope(env, expectedDev, { commitSeq: Boolean(resMqtt) });
        }
        return res;
      } catch (err) {
        const freshErrSeq = opts.volReqSeq === undefined || opts.volReqSeq === volSeq;
        if (isVolCmd && freshErrSeq && activeDevid === expectedDev) {
          syncVolUi(volMap.has(expectedDev) ? volMap.get(expectedDev) : null);
        }
        setDockBanner(fmtMqttErr(err, { context: "control", fallback: `指令 ${cmd} 失敗` }), true);
        return null;
      } finally {
        if (isVolCmd) decInFlightVol(expectedDev);
      }
    }

    async function runPlayback(action, body) {
      if (!activeDevid || !entitled) return null;
      const expectedDev = activeDevid;
      setDockBanner("");
      try {
        const res = await callApi(`/api/portal/devices/${encodeURIComponent(expectedDev)}/playback/${action}`, { method: "POST", body: JSON.stringify(body || {}) });
        if (res && res.playback) {
          applyEnvelope(res, expectedDev);
          if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof globalThis.CustomEvent === "function") {
            window.dispatchEvent(new globalThis.CustomEvent("bao:playback-updated", { detail: { devid: expectedDev, playback: res.playback, server_boot_id: res.server_boot_id || "" } }));
          }
        }
        return res;
      } catch (err) {
        setDockBanner((err && err.message) || "播放控制失敗", true);
        return null;
      }
    }

    async function transport(kind) {
      if (!activeDevid) return;
      const hasQ = entitled && Array.isArray(speakerSnap.tracks) && speakerSnap.tracks.length > 0;
      if (kind === "toggle") {
        const ms = getMediaState(speakerSnap);
        const playing = ms === "playing";
        if (hasQ) {
          if (playing) return runPlayback("pause", {});
          if (ms === "error" || ms === "stopped" || ms === "idle") {
            const curIdx = Number(speakerSnap.current_index);
            const idx = Number.isFinite(curIdx) && curIdx >= 0 ? curIdx : 0;
            return runPlayback("jump", { index: idx });
          }
          return runPlayback("resume", {});
        }
        return sendMqtt(playing ? "pause" : "play");
      }
      return hasQ ? runPlayback(kind, {}) : sendMqtt(kind);
    }

    function queueVolCommit(val) {
      const devAtStart = activeDevid;
      const v = clampVol(val);
      syncVolUi(v);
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
      currentPreview = track;
      browserQueue = Array.isArray(queueList) && queueList.length ? queueList : [track];
      browserIndex = Math.max(0, Math.min(index, browserQueue.length - 1));
      brwTitle.textContent = `試聽：${track.title || track.video_id}`;
      brwWrap.hidden = false;
      brwWrap.classList.remove("hidden");
      brwAudio.src = `/api/portal/media/preview/${encodeURIComponent(track.video_id)}.m4a`;
      if (typeof brwAudio.play === "function") brwAudio.play().catch(() => {});
    }

    async function bindDevice(devid, initialDet = null) {
      if (volTimer) { clearTimeout(volTimer); volTimer = null; }
      volSeq += 1;
      const prevDevid = activeDevid;
      activeDevid = devid || "";
      if (activeDevid && devSel.value !== activeDevid && Array.from(devSel.options || []).some((o) => o.value === activeDevid)) {
        devSel.value = activeDevid;
      }
      try { if (typeof window !== "undefined" && window.localStorage && activeDevid) window.localStorage.setItem(STORAGE_DEV, activeDevid); } catch {}
      if (activeDevid !== prevDevid) dispatchDeviceChanged(activeDevid);
      if (evtSrc && typeof evtSrc.close === "function") evtSrc.close();
      evtSrc = null;
      for (const b of [prevBtn, playBtn, nextBtn, muteBtn, ttsInp, ttsBtn, volSliderTop]) b.disabled = !activeDevid;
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
        if (mqRes.mqtt.volume !== undefined && mqRes.mqtt.volume !== null && !hasInFlightVol(activeDevid)) {
          volMap.set(activeDevid, clampVol(mqRes.mqtt.volume));
        }
        if (Object.prototype.hasOwnProperty.call(mqRes.mqtt, "mic_muted")) micMap.set(activeDevid, Boolean(mqRes.mqtt.mic_muted));
        if (Object.prototype.hasOwnProperty.call(mqRes.mqtt, "bluetooth_connected")) btMap.set(activeDevid, Boolean(mqRes.mqtt.bluetooth_connected));
      }
      if (activeDevid === devid) {
        if (volTimer === null && !hasInFlightVol(activeDevid)) syncVolUi(volMap.has(activeDevid) ? volMap.get(activeDevid) : null);
        syncMuteUi(Boolean(micMap.get(activeDevid)));
        syncBtUi(Boolean(btMap.get(activeDevid)));
        if (pbRes && pbRes.playback) applyEnvelope(pbRes, activeDevid);
        else if (!initialDet && !sseReceived) renderSnapshotDOM(null);
      }
    }

    prevBtn.addEventListener("click", () => transport("prev"));
    playBtn.addEventListener("click", () => transport("toggle"));
    nextBtn.addEventListener("click", () => transport("next"));
    muteBtn.addEventListener("click", () => sendMqtt(micMap.get(activeDevid) ? "mic_unmute" : "mic_mute"));
    volSliderTop.addEventListener("input", () => queueVolCommit(volSliderTop.value));
    brwStopBtn.addEventListener("click", () => {
      if (typeof brwAudio.pause === "function") brwAudio.pause();
      currentPreview = null;
      brwWrap.hidden = true;
      brwWrap.classList.add("hidden");
    });
    brwCastBtn.addEventListener("click", () => runBusy(brwCastBtn, "投放中…", () => currentPreview && runPlayback("play", { tracks: browserQueue.length ? browserQueue : [currentPreview], index: browserIndex })));
    ttsForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const text = String(ttsInp.value || "").trim();
      if (!text || !activeDevid) return;
      try {
        const res = await runBusy(ttsBtn, "送出中…", () => sendMqtt("tts_broadcast", { text }));
        if (res) {
          ttsInp.value = "";
          setDockBanner("已推播文字廣播至音箱。");
        }
      } finally {
        setBtn(ttsBtn, "broadcast", "文字廣播");
      }
    });
    devSel.addEventListener("change", () => {
      syncUrlDevidIfPresent(devSel.value);
      bindDevice(devSel.value);
      for (const id of ["device-select", "history-device-select"]) {
        const p = document.getElementById(id);
        if (p && p.value !== devSel.value && Array.from(p.options || []).some((o) => o.value === devSel.value)) {
          p.value = devSel.value;
          p.dispatchEvent(new Event("change"));
        }
      }
    });

    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("bao:playback-updated", (ev) => {
        const det = (ev && ev.detail) || {};
        if (det.devid && det.devid !== activeDevid) bindDevice(det.devid, det);
        else if (det.playback) applyEnvelope(det, "", { commitSeq: Boolean(det.mqtt) });
      });
    }

    (async () => {
      try { const res = await callApi("/api/portal/devices"); devices = Array.isArray(res && res.devices) ? res.devices : []; } catch { devices = []; }
      devSel.replaceChildren();
      if (!devices.length) devSel.appendChild(mkOpt("無已綁定音箱", ""));
      for (const d of devices) devSel.appendChild(mkOpt(d.nickname || d.devid, d.devid));
      const urlDevid = readUrlDevid();
      const pageSel = document.getElementById("device-select") || document.getElementById("history-device-select");
      let saved = "";
      try { saved = (typeof window !== "undefined" && window.localStorage && window.localStorage.getItem(STORAGE_DEV)) || ""; } catch {}
      const pick = (urlDevid && devices.some((d) => d.devid === urlDevid) && urlDevid)
        || (pageSel && pageSel.value && devices.some((d) => d.devid === pageSel.value) && pageSel.value)
        || (saved && devices.some((d) => d.devid === saved) && saved)
        || (devices[0] && devices[0].devid)
        || "";
      await bindDevice(pick);
    })();

    const api = {
      bindDevice,
      playBrowserTrack,
      renderSnapshot,
      applyEnvelope,
      loadPlaylists: () => Promise.resolve(),
      getActiveDevid: () => activeDevid || (devSel && devSel.value) || "",
      getSnapshot: () => speakerSnap,
      getDevices: () => devices.slice(),
      getCurrentTrack: () => currentPreview || speakerSnap.current_track,
    };
    globalThis.BaoGlobalDock = api;
    globalThis.BaoStickyPlayer = api;
    return api;
  };
})();
