/* Slim MQTT Remote Control coordinator wiring box_alarms, box_timers & box_playback_deck (A63). */
(function () {
  const SVG_NS = "http://www.w3.org/2000/svg";

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function svgIcon(paths, size = 16) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", String(size));
    svg.setAttribute("height", String(size));
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    for (const d of paths) {
      const p = document.createElementNS(SVG_NS, "path");
      p.setAttribute("d", d);
      svg.appendChild(p);
    }
    return svg;
  }

  function resolveMqttError(err, fallback) {
    const shared = globalThis.BaoPortalCommon && globalThis.BaoPortalCommon.formatMqttError;
    if (typeof shared === "function") return shared(err, { context: "control", fallback });
    const rawMsg = String((err && err.message) || "");
    if (/not subscribed|push topic/i.test(rawMsg)) {
      return "音箱已連線但尚未完成遠端推播訂閱，暫時無法從網頁遙控。請稍候幾秒後點「重新檢查連線」。";
    }
    if ((err && err.status === 409) || /mqtt|unreachable|downlink|broker|not active|offline|live :1883/i.test(rawMsg)) {
      return "音箱目前尚未連上遠端推播服務，暫時無法執行遙控指令。";
    }
    return rawMsg && /[\u4e00-\u9fff]/.test(rawMsg) ? rawMsg : fallback;
  }

  function formatPushNote(res) {
    const push = res && res.mqtt_push;
    if (!push) return "";
    if (push.pushed) return "（已同步至音箱）";
    const msg = String(push.message || "");
    if (msg && /[\u4e00-\u9fff]/.test(msg)) return `（${msg}）`;
    return `（${resolveMqttError({ message: msg, code: push.reason }, "音箱離線，已存待同步")}）`;
  }

  function setElVisible(node, visible) {
    if (!node) return;
    node.hidden = !visible;
    if (visible) node.classList.remove("hidden");
    else node.classList.add("hidden");
  }

  globalThis.initBoxControls = function initBoxControls(deps) {
    const { apiJson, setBanner, formatMqttError, withButtonBusy } = deps;
    const runBusy = typeof withButtonBusy === "function" ? withButtonBusy : async (_b, _l, fn) => fn();
    const mapMqttErr = (err, fallback) =>
      typeof formatMqttError === "function" ? formatMqttError(err, { context: "control", fallback }) : resolveMqttError(err, fallback);

    const statusEl = document.getElementById("box-controls-status");
    const alarmsPanel = document.getElementById("box-alarms-panel");
    const timersPanel = document.getElementById("box-timers-panel");
    const mqttPanel = document.getElementById("mqtt-remote-panel");
    const mqttOfflineNotice = document.getElementById("mqtt-offline-notice");
    const mqttRefreshBtn = document.getElementById("mqtt-refresh-btn");
    const mqttBadge = document.getElementById("mqtt-online-badge");
    const mqttMetaEl = document.getElementById("mqtt-status-meta");
    const mqttStatusEl = document.getElementById("mqtt-remote-status");
    const dndSyncHint = document.getElementById("dnd-sync-hint");
    if (!alarmsPanel || !timersPanel) return null;

    let currentDevid = "";
    const deviceVolMap = new Map();
    const deviceMicMap = new Map();
    const devicePlaybackMap = new Map();
    const playbackSeqMap = new Map();
    const playbackBootMap = new Map();
    const inFlightVolMap = new Map();
    let volReqSeq = 0;
    let volThrottleTimer = null;
    let lastSentVol = null;
    let volSlider = null;
    let volLbl = null;
    let micToggleBtn = null;
    let playToggleBtn = null;

    const clampVol = (v) => Math.max(0, Math.min(10, Math.round(Number(v) || 0)));
    const hasInFlightVol = (d) => Boolean(d && (inFlightVolMap.get(d) || 0) > 0);
    const incInFlightVol = (d) => { if (d) inFlightVolMap.set(d, (inFlightVolMap.get(d) || 0) + 1); };
    const decInFlightVol = (d) => {
      if (!d) return;
      const n = (inFlightVolMap.get(d) || 0) - 1;
      if (n > 0) inFlightVolMap.set(d, n);
      else inFlightVolMap.delete(d);
    };
    const readRespVolume = (res) => {
      if (!res || typeof res !== "object") return null;
      if (res.volume !== undefined && res.volume !== null) return res.volume;
      const deliv = res.delivery && typeof res.delivery === "object" ? res.delivery : null;
      if (deliv && deliv.volume !== undefined && deliv.volume !== null) return deliv.volume;
      return null;
    };
    const readRespMicMuted = (res) => {
      if (!res || typeof res !== "object") return undefined;
      if (Object.prototype.hasOwnProperty.call(res, "mic_muted")) return Boolean(res.mic_muted);
      const deliv = res.delivery && typeof res.delivery === "object" ? res.delivery : null;
      if (deliv && Object.prototype.hasOwnProperty.call(deliv, "mic_muted")) return Boolean(deliv.mic_muted);
      return undefined;
    };
    const getMediaState = (snap) => String((snap && (snap.media_state || snap.play_state)) || "idle").toLowerCase();

    function applyPlaybackState(devid, snap, bootIdRaw = "") {
      if (!devid || !snap) return false;
      const seqRaw = snap.state_seq;
      if (seqRaw !== undefined && seqRaw !== null && Number.isFinite(Number(seqRaw))) {
        const seq = Number(seqRaw);
        const bootId = String(bootIdRaw || snap.server_boot_id || "");
        const prevBoot = playbackBootMap.get(devid) || "";
        if (bootId && prevBoot && bootId !== prevBoot) {
          playbackBootMap.set(devid, bootId);
          playbackSeqMap.set(devid, seq);
        } else {
          if (bootId && !prevBoot) playbackBootMap.set(devid, bootId);
          const prevSeq = playbackSeqMap.has(devid) ? playbackSeqMap.get(devid) : -1;
          if (seq <= prevSeq) return false;
          playbackSeqMap.set(devid, seq);
        }
      }
      devicePlaybackMap.set(devid, snap);
      if (devid === currentDevid) syncPlayToggleUi(getMediaState(snap) === "paused");
      return true;
    }

    function dispatchPlaybackSnapshot(devid, resOrPb, bootId = "", mqtt = null) {
      const pb = (resOrPb && resOrPb.playback) || resOrPb;
      if (!pb || typeof pb !== "object") return;
      const effBoot = bootId || (resOrPb && resOrPb.server_boot_id) || pb.server_boot_id || "";
      applyPlaybackState(devid, pb, effBoot);
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof globalThis.CustomEvent === "function") {
        const detail = { devid, playback: pb, server_boot_id: effBoot };
        if (mqtt && typeof mqtt === "object") detail.mqtt = mqtt;
        window.dispatchEvent(new globalThis.CustomEvent("bao:playback-updated", { detail }));
      }
    }

    function syncVolUi(val) {
      if (val === null || val === undefined || !Number.isFinite(Number(val))) {
        if (volSlider) volSlider.value = "5";
        if (volLbl) {
          volLbl.textContent = "--";
          volLbl.title = "目前音量未知";
        }
        return null;
      }
      const v = clampVol(val);
      if (volSlider) volSlider.value = String(v);
      if (volLbl) {
        volLbl.textContent = `${v}/10`;
        volLbl.title = `目前音量 ${v} / 10`;
      }
      return v;
    }

    function syncMicToggleUi(muted) {
      if (!micToggleBtn) return;
      const isMuted = Boolean(muted);
      micToggleBtn.replaceChildren();
      micToggleBtn.appendChild(svgIcon(isMuted
        ? ["M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 5.84 1", "M19 10v2a7 7 0 0 1-11.9 4.95", "M12 19v3", "M2 2l20 20"]
        : ["M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z", "M19 10v2a7 7 0 0 1-14 0v-2", "M12 19v3"], 15));
      micToggleBtn.appendChild(document.createTextNode(isMuted ? " 解靜音" : " 靜音"));
      micToggleBtn.className = isMuted ? "btn btn-sm btn-danger" : "btn btn-sm";
      micToggleBtn.setAttribute("aria-pressed", isMuted ? "true" : "false");
      micToggleBtn.setAttribute("aria-label", isMuted ? "解除麥克風靜音" : "將麥克風靜音");
      micToggleBtn.title = isMuted ? "麥克風已靜音，點擊開啟" : "點擊將麥克風靜音";
    }

    function syncPlayToggleUi(isPaused) {
      if (!playToggleBtn) return;
      const paused = Boolean(isPaused);
      playToggleBtn.replaceChildren();
      playToggleBtn.appendChild(svgIcon(paused ? ["M6 4l14 8-14 8V4z"] : ["M7 4h4v16H7z", "M13 4h4v16h-4z"], 15));
      playToggleBtn.appendChild(document.createTextNode(paused ? " 繼續" : " 暫停"));
      playToggleBtn.setAttribute("data-mqtt-cmd", paused ? "play" : "pause");
      playToggleBtn.setAttribute("aria-pressed", paused ? "false" : "true");
      playToggleBtn.setAttribute("aria-label", paused ? "繼續播放" : "暫停播放");
    }

    function clearVolTimer() {
      if (volThrottleTimer !== null) {
        clearTimeout(volThrottleTimer);
        volThrottleTimer = null;
      }
    }

    async function sendMqttControl(command, extra) {
      if (!currentDevid) return null;
      if (mqttStatusEl) setBanner(mqttStatusEl, "");
      try {
        const devidAtSend = currentDevid;
        const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devidAtSend)}/mqtt/control`, {
          method: "POST",
          body: JSON.stringify(Object.assign({ command }, extra || {})),
        });
        const deliv = res.delivery || {};
        const pb = (res && res.playback) || deliv.playback;
        const resMqtt = (res && res.mqtt) || deliv.mqtt || null;
        if (pb) dispatchPlaybackSnapshot(devidAtSend, pb, (res && res.server_boot_id) || deliv.server_boot_id || "", resMqtt);
        const mid = deliv.message_id ? ` · ${String(deliv.message_id).slice(0, 8)}` : "";
        if (mqttStatusEl) setBanner(mqttStatusEl, `指令「${command}」已推播${mid}`);
        return res;
      } catch (err) {
        if (mqttStatusEl) setBanner(mqttStatusEl, mapMqttErr(err, `指令「${command}」失敗，請確認音箱連線狀態`), true);
        return null;
      }
    }

    async function dispatchVolumeSet(targetVol) {
      clearVolTimer();
      const nextVol = syncVolUi(targetVol);
      const devidAtSend = currentDevid;
      if (!devidAtSend) return false;
      const prevCommitted = deviceVolMap.has(devidAtSend) ? deviceVolMap.get(devidAtSend) : null;
      const seq = ++volReqSeq;
      lastSentVol = nextVol;
      incInFlightVol(devidAtSend);
      let res = null;
      try {
        res = await sendMqttControl("vol_set", { volume: nextVol });
      } finally {
        decInFlightVol(devidAtSend);
      }
      if (seq !== volReqSeq || currentDevid !== devidAtSend) return Boolean(res);
      if (res) {
        const rawVol = readRespVolume(res);
        const serverVol = rawVol !== null ? clampVol(rawVol) : nextVol;
        deviceVolMap.set(devidAtSend, serverVol);
        lastSentVol = serverVol;
        syncVolUi(serverVol);
        return true;
      }
      lastSentVol = null;
      syncVolUi(prevCommitted);
      return false;
    }

    async function adjustVolumeStep(delta, btn) {
      clearVolTimer();
      const devidAtSend = currentDevid;
      if (!devidAtSend) return false;
      const cmd = delta < 0 ? "vol_down" : "vol_up";
      const ok = await runBusy(btn, null, async () => {
        const prevCommitted = deviceVolMap.has(devidAtSend) ? deviceVolMap.get(devidAtSend) : null;
        const hasKnownVol = prevCommitted !== null && prevCommitted !== undefined;
        const nextVol = hasKnownVol ? syncVolUi(prevCommitted + delta) : null;
        const seq = ++volReqSeq;
        lastSentVol = nextVol;
        incInFlightVol(devidAtSend);
        let res = null;
        try {
          res = await sendMqttControl(cmd, { delta: Math.abs(delta) });
        } finally {
          decInFlightVol(devidAtSend);
        }
        if (seq === volReqSeq && currentDevid === devidAtSend) {
          if (res) {
            const rawVol = readRespVolume(res);
            if (rawVol !== null) {
              const serverVol = clampVol(rawVol);
              deviceVolMap.set(devidAtSend, serverVol);
              lastSentVol = serverVol;
              syncVolUi(serverVol);
              return true;
            }
            if (hasKnownVol) {
              deviceVolMap.set(devidAtSend, nextVol);
              lastSentVol = nextVol;
              syncVolUi(nextVol);
              return true;
            }
            lastSentVol = null;
            syncVolUi(null);
            return true;
          }
          lastSentVol = null;
          syncVolUi(prevCommitted);
        }
        return false;
      });
      return Boolean(ok);
    }

    async function toggleMicMute() {
      const devidAtSend = currentDevid;
      if (!devidAtSend) return false;
      const ok = await runBusy(micToggleBtn, null, async () => {
        const prevMuted = Boolean(deviceMicMap.get(devidAtSend));
        const targetMuted = !prevMuted;
        syncMicToggleUi(targetMuted);
        const res = await sendMqttControl(targetMuted ? "mic_mute" : "mic_unmute");
        if (currentDevid === devidAtSend) {
          if (res) {
            const respMuted = readRespMicMuted(res);
            const nextMuted = respMuted !== undefined ? respMuted : targetMuted;
            deviceMicMap.set(devidAtSend, nextMuted);
            syncMicToggleUi(nextMuted);
            return true;
          }
          syncMicToggleUi(prevMuted);
        }
        return false;
      });
      return Boolean(ok);
    }

    function buildRemoteScaffold() {
      if (!mqttPanel) return;
      mqttPanel.replaceChildren();

      const rowPlay = el("div", "transport-row section-gap-sm");
      const prevBtn = Object.assign(el("button", "btn btn-sm btn-icon"), { type: "button", title: "上一首" });
      prevBtn.setAttribute("aria-label", "上一首");
      prevBtn.setAttribute("data-mqtt-cmd", "prev");
      prevBtn.appendChild(svgIcon(["M19 20L9 12l10-8v16z", "M5 19V5"], 16));
      prevBtn.addEventListener("click", async () => {
        await sendMqttControl("prev");
      });

      playToggleBtn = Object.assign(el("button", "btn btn-sm btn-primary"), { type: "button", id: "mqtt-play-toggle-btn" });
      syncPlayToggleUi(false);
      playToggleBtn.addEventListener("click", async () => {
        const snap = currentDevid ? devicePlaybackMap.get(currentDevid) : null;
        const cmd = getMediaState(snap) === "paused" ? "play" : "pause";
        await sendMqttControl(cmd);
      });

      const nextBtn = Object.assign(el("button", "btn btn-sm btn-icon"), { type: "button", title: "下一首" });
      nextBtn.setAttribute("aria-label", "下一首");
      nextBtn.setAttribute("data-mqtt-cmd", "next");
      nextBtn.appendChild(svgIcon(["M5 4l10 8-10 8V4z", "M19 5v14"], 16));
      nextBtn.addEventListener("click", async () => {
        await sendMqttControl("next");
      });

      micToggleBtn = Object.assign(el("button", "btn btn-sm"), { type: "button", id: "mqtt-mic-toggle-btn" });
      syncMicToggleUi(false);
      micToggleBtn.addEventListener("click", toggleMicMute);

      const moreDetails = el("details", "more-menu");
      const moreSummary = el("summary", "btn btn-sm btn-icon");
      moreSummary.setAttribute("aria-label", "更多同步選項");
      moreSummary.title = "更多同步選項";
      moreSummary.appendChild(svgIcon(["M5 12h.01", "M12 12h.01", "M19 12h.01"], 16));
      const morePanel = el("div", "more-menu-panel");
      const syncAlarmBtn = Object.assign(el("button", "btn btn-sm"), { type: "button" });
      syncAlarmBtn.appendChild(svgIcon(["M12 22a8 8 0 1 0 0-16 8 8 0 0 0 0 16z", "M12 10v4l2.5 1.5"], 15));
      syncAlarmBtn.appendChild(el("span", null, "同步鬧鐘"));
      syncAlarmBtn.addEventListener("click", () => { moreDetails.open = false; sendMqttControl("alarm_sync"); });
      const syncDndBtn = Object.assign(el("button", "btn btn-sm"), { type: "button" });
      syncDndBtn.appendChild(svgIcon(["M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"], 15));
      syncDndBtn.appendChild(el("span", null, "同步勿擾"));
      syncDndBtn.addEventListener("click", () => { moreDetails.open = false; sendMqttControl("dnd_sync"); });
      morePanel.appendChild(syncAlarmBtn);
      morePanel.appendChild(syncDndBtn);
      moreDetails.appendChild(moreSummary);
      moreDetails.appendChild(morePanel);
      if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
        document.addEventListener("keydown", (ev) => { if (ev && ev.key === "Escape") moreDetails.open = false; });
        document.addEventListener("click", (ev) => { if (moreDetails.open && ev && ev.target && typeof moreDetails.contains === "function" && !moreDetails.contains(ev.target)) moreDetails.open = false; });
      }

      for (const n of [prevBtn, playToggleBtn, nextBtn, micToggleBtn, moreDetails]) rowPlay.appendChild(n);
      mqttPanel.appendChild(rowPlay);

      const rowVol = el("div", "vol-control-row section-gap-sm");
      const volDownBtn = Object.assign(el("button", "btn btn-icon vol-arrow-btn"), { type: "button", id: "mqtt-vol-down-btn", title: "降低音量" });
      volDownBtn.setAttribute("aria-label", "降低音量");
      volDownBtn.appendChild(svgIcon(["M15 18l-6-6 6-6"], 18));
      volDownBtn.addEventListener("click", () => adjustVolumeStep(-1, volDownBtn));

      volSlider = Object.assign(document.createElement("input"), { type: "range", min: "0", max: "10", step: "1", value: "5", id: "mqtt-vol-slider", className: "vol-slider" });
      volSlider.setAttribute("aria-label", "音箱音量");
      volSlider.addEventListener("input", () => {
        const nextVol = clampVol(volSlider.value);
        if (volLbl) {
          volLbl.textContent = `${nextVol}/10`;
          volLbl.title = `目前音量 ${nextVol} / 10`;
        }
        clearVolTimer();
        volThrottleTimer = setTimeout(() => {
          volThrottleTimer = null;
          if (nextVol !== lastSentVol) dispatchVolumeSet(nextVol);
        }, 180);
      });
      volSlider.addEventListener("change", () => {
        clearVolTimer();
        const nextVol = clampVol(volSlider.value);
        if (nextVol !== lastSentVol) return dispatchVolumeSet(nextVol);
        return undefined;
      });

      const volUpBtn = Object.assign(el("button", "btn btn-icon vol-arrow-btn"), { type: "button", id: "mqtt-vol-up-btn", title: "提高音量" });
      volUpBtn.setAttribute("aria-label", "提高音量");
      volUpBtn.appendChild(svgIcon(["M9 18l6-6-6-6"], 18));
      volUpBtn.addEventListener("click", () => adjustVolumeStep(1, volUpBtn));

      volLbl = Object.assign(el("span", "vol-readout", "--"), { id: "mqtt-vol-lbl", title: "目前音量未知" });
      volLbl.setAttribute("aria-live", "polite");

      for (const n of [volDownBtn, volSlider, volUpBtn, volLbl]) rowVol.appendChild(n);
      mqttPanel.appendChild(rowVol);

      const ttsForm = el("form", "tts-broadcast-row section-gap-sm");
      const ttsInp = Object.assign(document.createElement("input"), { type: "text", id: "mqtt-tts-input", className: "tts-broadcast-input", maxLength: 200, placeholder: "廣播文字（例如：吃晚餐囉）" });
      const ttsBtn = Object.assign(el("button", "btn btn-sm btn-primary"), { type: "submit" });
      ttsBtn.appendChild(svgIcon(["M4.9 19.1C1 15.2 1 8.8 4.9 4.9", "M19.1 4.9C23 8.8 23 15.2 19.1 19.1", "M12 12a1 1 0 1 0 0-.01z"], 15));
      ttsBtn.appendChild(el("span", null, "廣播"));
      ttsForm.appendChild(ttsInp);
      ttsForm.appendChild(ttsBtn);
      ttsForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const txt = String(ttsInp.value || "").trim();
        if (!txt) return;
        await sendMqttControl("tts_broadcast", { text: txt });
        ttsInp.value = "";
      });
      mqttPanel.appendChild(ttsForm);
    }

    function renderMqttStatus(mqtt) {
      const online = Boolean(mqtt && mqtt.online);
      const subscribed = mqtt && Object.prototype.hasOwnProperty.call(mqtt, "subscribed") ? Boolean(mqtt.subscribed) : online;
      const pushReady = online && subscribed;
      setElVisible(mqttPanel, pushReady);
      setElVisible(mqttOfflineNotice, !pushReady);
      if (mqtt && Object.prototype.hasOwnProperty.call(mqtt, "mic_muted")) {
        const muted = Boolean(mqtt.mic_muted);
        if (currentDevid) deviceMicMap.set(currentDevid, muted);
        syncMicToggleUi(muted);
      }
      if (mqtt && mqtt.volume !== undefined && mqtt.volume !== null) {
        if (volThrottleTimer === null && !hasInFlightVol(currentDevid)) {
          const v = clampVol(mqtt.volume);
          if (currentDevid) deviceVolMap.set(currentDevid, v);
          lastSentVol = v;
          syncVolUi(v);
        }
      }
      if (mqttOfflineNotice && !pushReady) {
        const spanEl = mqttOfflineNotice.querySelector ? mqttOfflineNotice.querySelector("span") : null;
        (spanEl || mqttOfflineNotice).textContent = online
          ? "音箱已連線，等待推播就緒後即可遠端控制。"
          : "音箱目前離線，上線後即可遙控音量、播放與廣播。";
      }
      if (mqttBadge) {
        const [txt, cls] = pushReady ? ["線上 · MQTT :1883", "badge badge-ok"] : online ? ["線上 · 推播未訂閱", "badge badge-warn"] : ["離線", "badge badge-off"];
        mqttBadge.textContent = txt;
        mqttBadge.className = cls;
      }
      if (dndSyncHint) {
        dndSyncHint.textContent = pushReady
          ? "音箱在線，儲存後將立即同步勿擾時段。"
          : online ? "推播尚未就緒，儲存後將於就緒時同步。" : "音箱離線，儲存後將於上線時同步。";
      }
      if (mqttMetaEl && mqtt) {
        const seen = mqtt.last_seen_at || "尚無紀錄";
        const sanTxt = mqtt.tls_san && mqtt.tls_san.ok ? "SAN 憑證相符" : "請確認 TLS SAN 與 DNS";
        mqttMetaEl.textContent = `主題：${mqtt.sub_topic || "-"} · 主機：${mqtt.endpoint_host || ""}（${sanTxt}）· 最近心跳：${seen}`;
      }
      return { online, subscribed, pushReady };
    }

    const alarmsCtrl = typeof globalThis.initBoxAlarms === "function"
      ? globalThis.initBoxAlarms({ alarmsPanel, statusEl, apiJson, setBanner, runBusy, mapMqttErr, formatPushNote, onReload: loadForDevice })
      : null;
    const timersCtrl = typeof globalThis.initBoxTimers === "function"
      ? globalThis.initBoxTimers({ timersPanel, statusEl, apiJson, setBanner, onReload: loadForDevice })
      : null;

    if (mqttRefreshBtn) {
      mqttRefreshBtn.addEventListener("click", () => runBusy(mqttRefreshBtn, "檢查中…", async () => {
        const devEl = document.getElementById("dock-dev-select") || document.getElementById("device-select");
        const targetDevid = currentDevid || (devEl && devEl.value) || "";
        if (!targetDevid) {
          if (mqttStatusEl) setBanner(mqttStatusEl, "尚未選擇音箱。", true);
          return;
        }
        currentDevid = targetDevid;
        if (mqttStatusEl) setBanner(mqttStatusEl, "");
        try {
          const mRes = await apiJson(`/api/portal/devices/${encodeURIComponent(targetDevid)}/mqtt/status`);
          const mqtt = (mRes && mRes.mqtt) || { online: false, subscribed: false };
          const state = renderMqttStatus(mqtt);
          if (mqttStatusEl) {
            const seen = mqtt.last_seen_at ? ` · 最近心跳：${mqtt.last_seen_at}` : "";
            const msg = state.pushReady
              ? `遠端連線正常（MQTT :1883 已連線且推播已就緒${seen}）。`
              : state.online
                ? `音箱已連上 MQTT（:1883），但尚未完成推播訂閱（${seen || "請稍候再檢查"}）。`
                : `音箱目前 MQTT 離線（尚未連線至遠端推播服務${seen}）。`;
            setBanner(mqttStatusEl, msg, !state.pushReady);
          }
          await loadForDevice(targetDevid);
        } catch (err) {
          if (mqttStatusEl) setBanner(mqttStatusEl, mapMqttErr(err, "檢查遠端連線狀態失敗，請稍後再試。"), true);
        }
      }));
    }

    buildRemoteScaffold();
    renderMqttStatus({ online: false });

    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("bao:playback-updated", (ev) => {
        const det = (ev && ev.detail) || {};
        if (det.devid && det.playback) applyPlaybackState(det.devid, det.playback, det.server_boot_id);
      });
      window.addEventListener("bao:device-telemetry", (ev) => {
        const det = (ev && ev.detail) || {};
        if (det.devid && det.playback) applyPlaybackState(det.devid, det.playback, det.server_boot_id);
        if (!det.devid || det.devid !== currentDevid) return;
        if (det.mqtt) renderMqttStatus(det.mqtt);
      });
    }

    async function loadForDevice(devid) {
      clearVolTimer();
      lastSentVol = null;
      currentDevid = devid || "";
      if (!currentDevid) return;
      syncVolUi(deviceVolMap.has(currentDevid) ? deviceVolMap.get(currentDevid) : null);
      syncMicToggleUi(Boolean(deviceMicMap.get(currentDevid)));
      syncPlayToggleUi(getMediaState(devicePlaybackMap.get(currentDevid)) === "paused");
      if (alarmsCtrl) alarmsCtrl.setDevid(currentDevid);
      if (timersCtrl) timersCtrl.setDevid(currentDevid);
      try {
        const [aRes, tRes, mRes, pRes] = await Promise.all([
          apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms`),
          apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/timers`),
          apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/mqtt/status`).catch(() => null),
          apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/playback`).catch(() => null),
        ]);
        if (mRes && mRes.mqtt) renderMqttStatus(mRes.mqtt);
        if (pRes && pRes.playback) applyPlaybackState(currentDevid, pRes.playback, pRes.server_boot_id);
        if (alarmsCtrl) alarmsCtrl.renderAlarms(aRes.alarms || [], aRes.active_nags || []);
        if (timersCtrl) timersCtrl.renderTimers(tRes.timers || []);
      } catch (err) {
        setBanner(statusEl, err.message || "載入鬧鐘與計時器失敗", true);
      }
    }

    return { loadForDevice };
  };
})();
