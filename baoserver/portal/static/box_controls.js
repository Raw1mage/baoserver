// Per-box Alarms, Timers & MQTT Remote Control UI controller (pure DOM APIs, zero HTML sinks).
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function formatPushNote(res) {
    const push = res && res.mqtt_push;
    if (!push) return "";
    if (push.pushed) return "（已透過 MQTT 即時推播至音箱）";
    const msg = String(push.message || "");
    if (msg && /[\u4e00-\u9fff]/.test(msg)) return `（${msg}）`;
    return `（${resolveMqttError({ message: msg, code: push.reason }, "音箱目前 MQTT 離線，已儲存於資料庫待同步")}）`;
  }

  function resolveMqttError(err, fallback) {
    const shared = globalThis.BaoPortalCommon && globalThis.BaoPortalCommon.formatMqttError;
    if (typeof shared === "function") return shared(err, { context: "control", fallback });
    const rawMsg = String((err && err.message) || "");
    if (/not subscribed|push topic/i.test(rawMsg)) {
      return "音箱已連線但尚未完成遠端推播訂閱，暫時無法從網頁遙控。請稍候幾秒後點「重新整理狀態」，或確認音箱遠端控制通道已就緒。";
    }
    if ((err && err.status === 409) || /mqtt|unreachable|downlink|broker|not active|offline|live :1883/i.test(rawMsg)) {
      return "音箱目前尚未連上遠端推播服務，暫時無法執行遙控指令。請確認音箱已開機並連網，或稍後點「重新整理狀態」再試。";
    }
    return rawMsg && /[\u4e00-\u9fff]/.test(rawMsg) ? rawMsg : fallback;
  }

  globalThis.initBoxControls = function initBoxControls(deps) {
    const { apiJson, setBanner, formatMqttError } = deps;
    const mapMqttErr = (err, fallback) =>
      typeof formatMqttError === "function"
        ? formatMqttError(err, { context: "control", fallback })
        : resolveMqttError(err, fallback);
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
        ["play", "▶ 播放", "btn btn-sm btn-primary"],
        ["pause", "⏸ 暫停", "btn btn-sm"],
        ["prev", "⏮ 上一首", "btn btn-sm"],
        ["next", "⏭ 下一首", "btn btn-sm"],
        ["mic_mute", "🔇 麥克風靜音", "btn btn-sm btn-danger"],
        ["mic_unmute", "🎙 解除靜音", "btn btn-sm"],
      ]) {
        const btn = el("button", cls, lbl);
        btn.type = "button";
        btn.setAttribute("data-mqtt-cmd", cmd);
        btn.addEventListener("click", () => sendMqttControl(cmd));
        rowPlay.appendChild(btn);
      }
      mqttPanel.appendChild(rowPlay);

      const rowVol = el("div", "actions section-gap-sm");
      const volSlider = document.createElement("input");
      volSlider.type = "range";
      volSlider.min = "0";
      volSlider.max = "10";
      volSlider.step = "1";
      volSlider.value = "5";
      volSlider.id = "mqtt-vol-slider";
      const volLbl = el("span", "muted", "音量：5 / 10");
      volSlider.addEventListener("input", () => {
        volLbl.textContent = `音量：${volSlider.value} / 10`;
      });
      const volSetBtn = el("button", "btn btn-sm btn-primary", "設定音量");
      volSetBtn.type = "button";
      volSetBtn.addEventListener("click", () => sendMqttControl("vol_set", { volume: Number(volSlider.value) }));
      const volDownBtn = el("button", "btn btn-sm", "🔉 音量 -1");
      volDownBtn.type = "button";
      volDownBtn.addEventListener("click", () => sendMqttControl("vol_down", { delta: 1 }));
      const volUpBtn = el("button", "btn btn-sm", "🔊 音量 +1");
      volUpBtn.type = "button";
      volUpBtn.addEventListener("click", () => sendMqttControl("vol_up", { delta: 1 }));
      rowVol.appendChild(volLbl);
      rowVol.appendChild(volSlider);
      rowVol.appendChild(volSetBtn);
      rowVol.appendChild(volDownBtn);
      rowVol.appendChild(volUpBtn);
      mqttPanel.appendChild(rowVol);

      const ttsForm = el("form", "actions section-gap-sm");
      const ttsInp = document.createElement("input");
      ttsInp.type = "text";
      ttsInp.id = "mqtt-tts-input";
      ttsInp.maxLength = 200;
      ttsInp.placeholder = "輸入即時語音廣播文字（例如：吃晚餐囉）";
      const ttsBtn = el("button", "btn btn-sm btn-primary", "📢 語音廣播");
      ttsBtn.type = "submit";
      const syncAlarmBtn = el("button", "btn btn-sm", "⏰ 同步鬧鐘");
      syncAlarmBtn.type = "button";
      syncAlarmBtn.addEventListener("click", () => sendMqttControl("alarm_sync"));
      const syncDndBtn = el("button", "btn btn-sm", "🌙 同步勿擾");
      syncDndBtn.type = "button";
      syncDndBtn.addEventListener("click", () => sendMqttControl("dnd_sync"));
      ttsForm.appendChild(ttsInp);
      ttsForm.appendChild(ttsBtn);
      ttsForm.appendChild(syncAlarmBtn);
      ttsForm.appendChild(syncDndBtn);
      ttsForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const txt = String(ttsInp.value || "").trim();
        if (!txt) return;
        await sendMqttControl("tts_broadcast", { text: txt });
        ttsInp.value = "";
      });
      mqttPanel.appendChild(ttsForm);
    }

    function buildAlarmScaffold() {
      alarmsPanel.replaceChildren();
      alarmsPanel.appendChild(el("h3", null, "本機鬧鐘"));
      const form = el("form", "actions section-gap-sm");
      const timeInp = document.createElement("input");
      timeInp.type = "time";
      timeInp.value = "07:30";
      timeInp.required = true;
      const repSel = document.createElement("select");
      for (const [val, txt] of [
        ["", "單次"],
        ["daily", "每天"],
        ["weekdays", "平日 (一~五)"],
        ["weekends", "週末"],
      ]) {
        repSel.appendChild(new Option(txt, val));
      }
      const lblInp = document.createElement("input");
      lblInp.type = "text";
      lblInp.placeholder = "備註（選填）";
      lblInp.maxLength = 64;
      const addBtn = el("button", "btn btn-sm btn-primary", "新增鬧鐘");
      addBtn.type = "submit";
      form.appendChild(timeInp);
      form.appendChild(repSel);
      form.appendChild(lblInp);
      form.appendChild(addBtn);

      const listDiv = el("div", "section-gap-sm");
      listDiv.id = "box-alarms-list";
      alarmsPanel.appendChild(form);
      alarmsPanel.appendChild(listDiv);

      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        if (!currentDevid) return;
        try {
          const res = await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms`, {
            method: "POST",
            body: JSON.stringify({
              time_hhmm: timeInp.value,
              repeat_mask: repSel.value,
              label: lblInp.value,
              enabled: true,
            }),
          });
          lblInp.value = "";
          setBanner(statusEl, "已新增鬧鐘" + formatPushNote(res));
          await loadForDevice(currentDevid);
        } catch (err) {
          setBanner(statusEl, err.message || "新增鬧鐘失敗", true);
        }
      });
    }

    function buildTimerScaffold() {
      timersPanel.replaceChildren();
      timersPanel.appendChild(el("h3", null, "倒數計時器"));
      const form = el("form", "actions section-gap-sm");
      const secInp = document.createElement("input");
      secInp.type = "number";
      secInp.min = "1";
      secInp.max = "86400";
      secInp.value = "300";
      secInp.required = true;
      const lblInp = document.createElement("input");
      lblInp.type = "text";
      lblInp.placeholder = "計時用途（例如：泡麵 5 分鐘）";
      lblInp.maxLength = 64;
      const addBtn = el("button", "btn btn-sm btn-primary", "啟動計時（秒）");
      addBtn.type = "submit";
      form.appendChild(secInp);
      form.appendChild(lblInp);
      form.appendChild(addBtn);

      const listDiv = el("div", "section-gap-sm");
      listDiv.id = "box-timers-list";
      timersPanel.appendChild(form);
      timersPanel.appendChild(listDiv);

      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        if (!currentDevid) return;
        try {
          await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/timers`, {
            method: "POST",
            body: JSON.stringify({
              duration_sec: Number(secInp.value),
              label: lblInp.value,
            }),
          });
          lblInp.value = "";
          setBanner(statusEl, "已新增倒數計時。");
          await loadForDevice(currentDevid);
        } catch (err) {
          setBanner(statusEl, err.message || "新增計時器失敗", true);
        }
      });
    }

    function setElVisible(node, visible) {
      if (!node) return;
      node.hidden = !visible;
      if (visible) node.classList.remove("hidden");
      else node.classList.add("hidden");
    }

    function renderMqttStatus(mqtt) {
      const online = Boolean(mqtt && mqtt.online);
      const subscribed =
        mqtt && Object.prototype.hasOwnProperty.call(mqtt, "subscribed") ? Boolean(mqtt.subscribed) : online;
      const pushReady = online && subscribed;
      setElVisible(mqttPanel, pushReady);
      setElVisible(mqttOfflineNotice, !pushReady);
      if (mqttBadge) {
        if (pushReady) {
          mqttBadge.textContent = "線上 · MQTT :1883";
          mqttBadge.className = "badge badge-ok";
        } else if (online) {
          mqttBadge.textContent = "線上 · 推播未訂閱";
          mqttBadge.className = "badge badge-warn";
        } else {
          mqttBadge.textContent = "離線";
          mqttBadge.className = "badge badge-off";
        }
      }
      if (dndSyncHint) {
        if (pushReady) {
          dndSyncHint.textContent = "音箱目前在線，儲存後將立即透過 MQTT 推播勿擾時段。";
        } else if (online) {
          dndSyncHint.textContent = "音箱已連線但尚未完成推播訂閱，儲存後將寫入資料庫並於就緒後同步。";
        } else {
          dndSyncHint.textContent = "音箱目前 MQTT 離線，儲存後將先寫入資料庫並於連線後同步。";
        }
      }
      if (mqttMetaEl && mqtt) {
        const seen = mqtt.last_seen_at || "尚無紀錄";
        const host = mqtt.endpoint_host || "";
        const sanTxt = mqtt.tls_san && mqtt.tls_san.ok ? "SAN 憑證相符" : "請確認 TLS SAN 與 DNS";
        mqttMetaEl.textContent = `主題：${mqtt.sub_topic || "-"} · 主機：${host}（${sanTxt}）· 最近心跳：${seen}`;
      }
    }

    if (mqttRefreshBtn) {
      mqttRefreshBtn.addEventListener("click", () => {
        if (currentDevid) loadForDevice(currentDevid);
      });
    }

    buildRemoteScaffold();
    buildAlarmScaffold();
    buildTimerScaffold();
    renderMqttStatus({ online: false });

    async function loadForDevice(devid) {
      currentDevid = devid || "";
      if (!currentDevid) return;
      try {
        const [aRes, tRes, mRes] = await Promise.all([
          apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms`),
          apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/timers`),
          apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/mqtt/status`).catch(() => null),
        ]);
        if (mRes && mRes.mqtt) renderMqttStatus(mRes.mqtt);
        const alList = document.getElementById("box-alarms-list");
        const tmList = document.getElementById("box-timers-list");
        if (alList) {
          alList.replaceChildren();
          const alarms = aRes.alarms || [];
          if (!alarms.length) {
            alList.appendChild(el("p", "muted", "尚未設定鬧鐘。"));
          } else {
            for (const al of alarms) {
              const row = el("div", "cred-item");
              row.appendChild(
                el(
                  "span",
                  null,
                  `${al.time_hhmm} ${al.repeat_mask || "單次"} ${al.label ? `(${al.label})` : ""} · ${al.enabled ? "啟用" : "停用"}`
                )
              );
              const acts = el("div", "actions");
              const togBtn = el("button", "btn btn-sm", al.enabled ? "停用" : "啟用");
              togBtn.type = "button";
              togBtn.addEventListener("click", async () => {
                const res = await apiJson(
                  `/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms/${encodeURIComponent(al.alarm_id)}`,
                  { method: "PATCH", body: JSON.stringify({ enabled: !al.enabled }) }
                );
                setBanner(statusEl, "已更新鬧鐘狀態" + formatPushNote(res));
                await loadForDevice(currentDevid);
              });
              const delBtn = el("button", "btn btn-danger btn-sm", "刪除");
              delBtn.type = "button";
              delBtn.addEventListener("click", async () => {
                const res = await apiJson(
                  `/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms/${encodeURIComponent(al.alarm_id)}`,
                  { method: "DELETE" }
                );
                setBanner(statusEl, "已刪除鬧鐘" + formatPushNote(res));
                await loadForDevice(currentDevid);
              });
              acts.appendChild(togBtn);
              acts.appendChild(delBtn);
              row.appendChild(acts);
              alList.appendChild(row);
            }
          }
        }
        if (tmList) {
          tmList.replaceChildren();
          const timers = tRes.timers || [];
          if (!timers.length) {
            tmList.appendChild(el("p", "muted", "目前無進行中或歷史計時器。"));
          } else {
            for (const tm of timers) {
              const row = el("div", "cred-item");
              row.appendChild(
                el("span", null, `${tm.duration_sec}s · ${tm.status} · ${tm.label || "計時"} (${tm.fire_at})`)
              );
              if (tm.status === "armed") {
                const canBtn = el("button", "btn btn-danger btn-sm", "取消");
                canBtn.type = "button";
                canBtn.addEventListener("click", async () => {
                  await apiJson(
                    `/api/portal/devices/${encodeURIComponent(currentDevid)}/timers/${encodeURIComponent(tm.timer_id)}`,
                    { method: "DELETE" }
                  );
                  await loadForDevice(currentDevid);
                });
                row.appendChild(canBtn);
              }
              tmList.appendChild(row);
            }
          }
        }
      } catch (err) {
        setBanner(statusEl, err.message || "載入鬧鐘與計時器失敗", true);
      }
    }

    return { loadForDevice };
  };
})();
