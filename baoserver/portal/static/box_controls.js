/* Slim MQTT Remote Control coordinator wiring box_alarms, box_timers & box_playback_deck (A63). */
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function resolveMqttError(err, fallback) {
    const shared = globalThis.BaoPortalCommon && globalThis.BaoPortalCommon.formatMqttError;
    if (typeof shared === "function") return shared(err, { context: "control", fallback });
    const rawMsg = String((err && err.message) || "");
    if (/not subscribed|push topic/i.test(rawMsg)) {
      return "音箱已連線但尚未完成遠端推播訂閱，暫時無法從網頁遙控。請稍候幾秒後點「重新檢查連線」，或確認音箱遠端控制通道已就緒。";
    }
    if ((err && err.status === 409) || /mqtt|unreachable|downlink|broker|not active|offline|live :1883/i.test(rawMsg)) {
      return "音箱目前尚未連上遠端推播服務，暫時無法執行遙控指令。請確認音箱已開機並連網，或稍後點「重新檢查連線」再試。";
    }
    return rawMsg && /[\u4e00-\u9fff]/.test(rawMsg) ? rawMsg : fallback;
  }

  function formatPushNote(res) {
    const push = res && res.mqtt_push;
    if (!push) return "";
    if (push.pushed) return "（已透過 MQTT 即時推播至音箱）";
    const msg = String(push.message || "");
    if (msg && /[\u4e00-\u9fff]/.test(msg)) return `（${msg}）`;
    return `（${resolveMqttError({ message: msg, code: push.reason }, "音箱目前 MQTT 離線，已儲存於資料庫待同步")}）`;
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
    const deckEl = document.getElementById("box-playback-deck");
    if (!alarmsPanel || !timersPanel) return null;

    let currentDevid = "";

    async function sendMqttControl(command, extra) {
      if (!currentDevid) return;
      if (mqttStatusEl) setBanner(mqttStatusEl, "");
      try {
        const res = await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/mqtt/control`, {
          method: "POST",
          body: JSON.stringify(Object.assign({ command }, extra || {})),
        });
        const deliv = res.delivery || {};
        const mid = deliv.message_id ? ` · ${String(deliv.message_id).slice(0, 8)}` : "";
        if (mqttStatusEl) setBanner(mqttStatusEl, `指令「${command}」已推播${mid}`);
      } catch (err) {
        if (mqttStatusEl) setBanner(mqttStatusEl, mapMqttErr(err, `指令「${command}」失敗，請確認音箱連線狀態`), true);
      }
    }

    function buildRemoteScaffold() {
      if (!mqttPanel) return;
      mqttPanel.replaceChildren();
      const rowPlay = el("div", "actions section-gap-sm");
      for (const [cmd, lbl, cls] of [
        ["play", "▶ 播放", "btn btn-sm btn-primary"], ["pause", "⏸ 暫停", "btn btn-sm"],
        ["prev", "⏮ 上一首", "btn btn-sm"], ["next", "⏭ 下一首", "btn btn-sm"],
        ["mic_mute", "🔇 麥克風靜音", "btn btn-sm btn-danger"], ["mic_unmute", "🎙 解除靜音", "btn btn-sm"],
      ]) {
        const btn = el("button", cls, lbl);
        btn.type = "button";
        btn.setAttribute("data-mqtt-cmd", cmd);
        btn.addEventListener("click", () => sendMqttControl(cmd));
        rowPlay.appendChild(btn);
      }
      mqttPanel.appendChild(rowPlay);

      const rowVol = el("div", "actions section-gap-sm");
      const volSlider = Object.assign(document.createElement("input"), { type: "range", min: "0", max: "10", step: "1", value: "5", id: "mqtt-vol-slider" });
      const volLbl = el("span", "muted", "音量：5 / 10");
      volSlider.addEventListener("input", () => { volLbl.textContent = `音量：${volSlider.value} / 10`; });
      const volSetBtn = Object.assign(el("button", "btn btn-sm btn-primary", "設定音量"), { type: "button" });
      volSetBtn.addEventListener("click", () => sendMqttControl("vol_set", { volume: Number(volSlider.value) }));
      const volDownBtn = Object.assign(el("button", "btn btn-sm", "🔉 音量 -1"), { type: "button" });
      volDownBtn.addEventListener("click", () => sendMqttControl("vol_down", { delta: 1 }));
      const volUpBtn = Object.assign(el("button", "btn btn-sm", "🔊 音量 +1"), { type: "button" });
      volUpBtn.addEventListener("click", () => sendMqttControl("vol_up", { delta: 1 }));
      for (const n of [volLbl, volSlider, volSetBtn, volDownBtn, volUpBtn]) rowVol.appendChild(n);
      mqttPanel.appendChild(rowVol);

      const ttsForm = el("form", "actions section-gap-sm");
      const ttsInp = Object.assign(document.createElement("input"), { type: "text", id: "mqtt-tts-input", maxLength: 200, placeholder: "輸入即時語音廣播文字（例如：吃晚餐囉）" });
      const ttsBtn = Object.assign(el("button", "btn btn-sm btn-primary", "📢 語音廣播"), { type: "submit" });
      const syncAlarmBtn = Object.assign(el("button", "btn btn-sm", "⏰ 同步鬧鐘"), { type: "button" });
      syncAlarmBtn.addEventListener("click", () => sendMqttControl("alarm_sync"));
      const syncDndBtn = Object.assign(el("button", "btn btn-sm", "🌙 同步勿擾"), { type: "button" });
      syncDndBtn.addEventListener("click", () => sendMqttControl("dnd_sync"));
      for (const n of [ttsInp, ttsBtn, syncAlarmBtn, syncDndBtn]) ttsForm.appendChild(n);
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
      if (mqttOfflineNotice && !pushReady) {
        const spanEl = mqttOfflineNotice.querySelector ? mqttOfflineNotice.querySelector("span") : null;
        (spanEl || mqttOfflineNotice).textContent = online
          ? "音箱已連線（MQTT :1883），但尚未完成遠端推播訂閱，請稍候幾秒後再點「重新檢查連線」。"
          : "音箱目前尚未連上遠端遙控通道，待音箱上線後即可在這裡遙控音量、播放或請它說話。下方的設定仍可先編輯並儲存。";
      }
      if (mqttBadge) {
        const [txt, cls] = pushReady ? ["線上 · MQTT :1883", "badge badge-ok"] : online ? ["線上 · 推播未訂閱", "badge badge-warn"] : ["離線", "badge badge-off"];
        mqttBadge.textContent = txt;
        mqttBadge.className = cls;
      }
      if (dndSyncHint) {
        dndSyncHint.textContent = pushReady
          ? "音箱目前在線，儲存後將立即透過 MQTT 推播勿擾時段。"
          : online ? "音箱已連線但尚未完成推播訂閱，儲存後將寫入資料庫並於就緒後同步。" : "音箱目前 MQTT 離線，儲存後將先寫入資料庫並於連線後同步。";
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
    const deckCtrl = typeof globalThis.initBoxPlaybackDeck === "function" && deckEl
      ? globalThis.initBoxPlaybackDeck({ deckEl, statusEl: mqttStatusEl || statusEl, apiJson, setBanner, withButtonBusy: runBusy, onAlarmBound: loadForDevice })
      : null;

    if (mqttRefreshBtn) {
      mqttRefreshBtn.addEventListener("click", () => runBusy(mqttRefreshBtn, "檢查中…", async () => {
        const devEl = document.getElementById("device-select");
        const targetDevid = currentDevid || (devEl && devEl.value) || "";
        if (!targetDevid) {
          if (mqttStatusEl) setBanner(mqttStatusEl, "尚未選擇任何音箱，請先選擇要檢查的音箱。", true);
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
              ? `遠端連線正常（MQTT :1883 已連線且推播已就緒${seen}），可使用下方遙控功能。`
              : state.online
                ? `音箱已連上 MQTT（:1883），但尚未完成推播訂閱（無法接收遠端指令${seen}）。請稍候幾秒後再點「重新檢查連線」。`
                : `音箱目前 MQTT 離線（尚未連線至遠端推播服務${seen}），請確認音箱已開機並連網後再按「重新檢查連線」。`;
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

    async function loadForDevice(devid) {
      currentDevid = devid || "";
      if (!currentDevid) return;
      if (alarmsCtrl) alarmsCtrl.setDevid(currentDevid);
      if (timersCtrl) timersCtrl.setDevid(currentDevid);
      try {
        const [aRes, tRes, mRes] = await Promise.all([
          apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms`),
          apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/timers`),
          apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/mqtt/status`).catch(() => null),
        ]);
        if (mRes && mRes.mqtt) renderMqttStatus(mRes.mqtt);
        if (alarmsCtrl) alarmsCtrl.renderAlarms(aRes.alarms || []);
        if (timersCtrl) timersCtrl.renderTimers(tRes.timers || []);
        if (deckCtrl) await deckCtrl.loadForDevice(currentDevid);
      } catch (err) {
        setBanner(statusEl, err.message || "載入鬧鐘與計時器失敗", true);
      }
    }

    return { loadForDevice };
  };
})();
