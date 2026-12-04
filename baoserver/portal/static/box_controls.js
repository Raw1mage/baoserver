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
      return "音箱已連線但尚未完成遠端推播訂閱，暫時無法從網頁遙控。請稍候幾秒後點「重新檢查連線」，或確認音箱遠端控制通道已就緒。";
    }
    if ((err && err.status === 409) || /mqtt|unreachable|downlink|broker|not active|offline|live :1883/i.test(rawMsg)) {
      return "音箱目前尚未連上遠端推播服務，暫時無法執行遙控指令。請確認音箱已開機並連網，或稍後點「重新檢查連線」再試。";
    }
    return rawMsg && /[\u4e00-\u9fff]/.test(rawMsg) ? rawMsg : fallback;
  }

  globalThis.initBoxControls = function initBoxControls(deps) {
    const { apiJson, setBanner, formatMqttError, withButtonBusy } = deps;
    const runBusy =
      typeof withButtonBusy === "function" ? withButtonBusy : async (_btn, _lbl, fn) => fn();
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

    function pad2(v) {
      const n = Math.max(0, parseInt(String(v), 10) || 0);
      return String(n).padStart(2, "0");
    }

    function buildAlarmScaffold() {
      alarmsPanel.replaceChildren();
      alarmsPanel.appendChild(el("h3", null, "本機鬧鐘"));
      const form = el("form", "alarm-create-form section-gap-sm");
      form.id = "alarm-create-form";

      const picker = el("div", "alarm-time-picker");
      picker.id = "alarm-time-picker";

      function buildUnitStepper(idPrefix, labelText, ariaLabel, maxVal, defaultVal) {
        const grp = el("div", "alarm-unit-group");
        const lbl = el("label", "alarm-unit-label", labelText);
        lbl.setAttribute("for", `${idPrefix}-select`);

        const stepper = el("div", "alarm-stepper");
        const decBtn = el("button", "btn btn-sm alarm-step-btn", "−");
        decBtn.type = "button";
        decBtn.id = `${idPrefix}-dec`;
        decBtn.setAttribute("aria-label", `減少一${labelText === "時" ? "小時" : "分鐘"}`);

        const sel = document.createElement("select");
        sel.id = `${idPrefix}-select`;
        sel.className = "alarm-unit-select";
        sel.setAttribute("aria-label", ariaLabel);
        for (let i = 0; i < maxVal; i += 1) {
          const val = pad2(i);
          sel.appendChild(new Option(val, val));
        }
        sel.value = defaultVal;

        const incBtn = el("button", "btn btn-sm alarm-step-btn", "+");
        incBtn.type = "button";
        incBtn.id = `${idPrefix}-inc`;
        incBtn.setAttribute("aria-label", `增加一${labelText === "時" ? "小時" : "分鐘"}`);

        stepper.appendChild(decBtn);
        stepper.appendChild(sel);
        stepper.appendChild(incBtn);
        grp.appendChild(lbl);
        grp.appendChild(stepper);
        return { grp, sel, decBtn, incBtn };
      }

      const hourUnit = buildUnitStepper("alarm-hour", "時", "鬧鐘小時", 24, "07");
      const colon = el("span", "alarm-time-colon", ":");
      colon.setAttribute("aria-hidden", "true");
      const minUnit = buildUnitStepper("alarm-minute", "分", "鬧鐘分鐘", 60, "30");

      picker.appendChild(hourUnit.grp);
      picker.appendChild(colon);
      picker.appendChild(minUnit.grp);

      const quickRow = el("div", "alarm-quick-row");
      quickRow.appendChild(el("span", "muted alarm-quick-label", "快速選取："));
      const quickMinBtns = [];
      for (const qm of ["00", "15", "30", "45"]) {
        const qb = el("button", "btn btn-sm alarm-quick-chip", `${qm} 分`);
        qb.type = "button";
        qb.setAttribute("data-quick-min", qm);
        qb.addEventListener("click", () => {
          minUnit.sel.value = qm;
          syncQuickChips();
        });
        quickMinBtns.push({ min: qm, btn: qb });
        quickRow.appendChild(qb);
      }
      const midnightBtn = el("button", "btn btn-sm alarm-quick-chip", "00:00");
      midnightBtn.type = "button";
      midnightBtn.id = "alarm-quick-midnight";
      midnightBtn.setAttribute("data-quick-time", "00:00");
      midnightBtn.addEventListener("click", () => {
        hourUnit.sel.value = "00";
        minUnit.sel.value = "00";
        syncQuickChips();
      });
      quickRow.appendChild(midnightBtn);

      function syncQuickChips() {
        const curH = pad2(hourUnit.sel.value);
        const curM = pad2(minUnit.sel.value);
        for (const item of quickMinBtns) {
          const active = curM === item.min;
          if (active) item.btn.classList.add("is-active");
          else item.btn.classList.remove("is-active");
          item.btn.setAttribute("aria-pressed", active ? "true" : "false");
        }
        const isMidnight = curH === "00" && curM === "00";
        if (isMidnight) midnightBtn.classList.add("is-active");
        else midnightBtn.classList.remove("is-active");
        midnightBtn.setAttribute("aria-pressed", isMidnight ? "true" : "false");
      }

      function stepUnit(sel, delta, modulus) {
        const cur = parseInt(sel.value, 10);
        const base = Number.isFinite(cur) ? cur : 0;
        sel.value = pad2((base + delta + modulus) % modulus);
        syncQuickChips();
      }

      hourUnit.decBtn.addEventListener("click", () => stepUnit(hourUnit.sel, -1, 24));
      hourUnit.incBtn.addEventListener("click", () => stepUnit(hourUnit.sel, 1, 24));
      minUnit.decBtn.addEventListener("click", () => stepUnit(minUnit.sel, -1, 60));
      minUnit.incBtn.addEventListener("click", () => stepUnit(minUnit.sel, 1, 60));
      hourUnit.sel.addEventListener("change", syncQuickChips);
      minUnit.sel.addEventListener("change", syncQuickChips);
      syncQuickChips();

      const metaRow = el("div", "actions alarm-meta-row");
      const repSel = document.createElement("select");
      repSel.id = "alarm-repeat-select";
      repSel.setAttribute("aria-label", "重複週期");
      for (const [val, txt] of [
        ["", "單次"],
        ["daily", "每天"],
        ["weekdays", "平日 (一~五)"],
        ["weekends", "週末"],
      ]) {
        repSel.appendChild(new Option(txt, val));
      }
      const lblInp = document.createElement("input");
      lblInp.id = "alarm-label-input";
      lblInp.type = "text";
      lblInp.placeholder = "備註（選填）";
      lblInp.maxLength = 64;
      metaRow.appendChild(repSel);
      metaRow.appendChild(lblInp);

      const ringtoneRow = el("div", "actions alarm-ringtone-row");
      const ringtoneLbl = el("label", "alarm-unit-label", "鬧鈴型態");
      ringtoneLbl.setAttribute("for", "alarm-ringtone-type");
      const ringtoneSel = document.createElement("select");
      ringtoneSel.id = "alarm-ringtone-type";
      ringtoneSel.setAttribute("aria-label", "鬧鈴型態");
      ringtoneSel.appendChild(new Option("原廠預設鈴聲", "default"));
      ringtoneSel.appendChild(new Option("自選 YouTube 連結", "youtube"));
      ringtoneRow.appendChild(ringtoneLbl);
      ringtoneRow.appendChild(ringtoneSel);

      const ytGroup = el("div", "alarm-yt-fields hidden");
      ytGroup.id = "alarm-yt-group";
      ytGroup.hidden = true;
      const ytUrlInp = document.createElement("input");
      ytUrlInp.id = "alarm-yt-url";
      ytUrlInp.type = "text";
      ytUrlInp.placeholder = "貼上 YouTube 影片網址或 11 碼影片 ID（例：https://www.youtube.com/watch?v=...）";
      const ytTitleInp = document.createElement("input");
      ytTitleInp.id = "alarm-yt-title";
      ytTitleInp.type = "text";
      ytTitleInp.maxLength = 120;
      ytTitleInp.placeholder = "曲名顯示名稱（選填，例：晨間鋼琴輕音樂）";
      const ytHint = el("p", "muted", "響鈴時將即時串流該 YouTube 曲目循環播放；若網路異常會自動改播備援提示音。");
      ytGroup.appendChild(ytUrlInp);
      ytGroup.appendChild(ytTitleInp);
      ytGroup.appendChild(ytHint);

      const submitRow = el("div", "actions");
      const addBtn = el("button", "btn btn-sm btn-primary", "新增鬧鐘");
      addBtn.id = "alarm-submit-btn";
      addBtn.type = "submit";
      const cancelEditBtn = el("button", "btn btn-sm hidden", "取消編輯");
      cancelEditBtn.id = "alarm-edit-cancel-btn";
      cancelEditBtn.type = "button";
      cancelEditBtn.hidden = true;
      submitRow.appendChild(addBtn);
      submitRow.appendChild(cancelEditBtn);

      let editingAlarmId = "";

      function syncRingtoneVisibility() {
        const isYt = ringtoneSel.value === "youtube";
        setElVisible(ytGroup, isYt);
        ytUrlInp.required = isYt;
      }

      function resetAlarmForm() {
        editingAlarmId = "";
        lblInp.value = "";
        ringtoneSel.value = "default";
        ytUrlInp.value = "";
        ytTitleInp.value = "";
        addBtn.textContent = "新增鬧鐘";
        setElVisible(cancelEditBtn, false);
        syncRingtoneVisibility();
      }

      function enterEditAlarm(al) {
        editingAlarmId = String(al.alarm_id || "");
        const [hh, mm] = String(al.time_hhmm || "07:30").split(":");
        hourUnit.sel.value = pad2(hh);
        minUnit.sel.value = pad2(mm);
        syncQuickChips();
        repSel.value = al.repeat_mask || "";
        lblInp.value = al.label || "";
        ringtoneSel.value = al.ringtone_type === "youtube" ? "youtube" : "default";
        ytUrlInp.value = al.ringtone_source || al.ringtone_video_id || "";
        ytTitleInp.value = al.ringtone_title || "";
        addBtn.textContent = "儲存鬧鐘變更";
        setElVisible(cancelEditBtn, true);
        syncRingtoneVisibility();
        if (typeof form.scrollIntoView === "function") form.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }

      ringtoneSel.addEventListener("change", syncRingtoneVisibility);
      cancelEditBtn.addEventListener("click", resetAlarmForm);
      syncRingtoneVisibility();
      form.__enterEditAlarm = enterEditAlarm;

      form.appendChild(picker);
      form.appendChild(quickRow);
      form.appendChild(metaRow);
      form.appendChild(ringtoneRow);
      form.appendChild(ytGroup);
      form.appendChild(submitRow);

      const listDiv = el("div", "section-gap-sm");
      listDiv.id = "box-alarms-list";
      alarmsPanel.appendChild(form);
      alarmsPanel.appendChild(listDiv);

      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        if (!currentDevid) return;
        const timeHhmm = `${pad2(hourUnit.sel.value)}:${pad2(minUnit.sel.value)}`;
        const rtype = ringtoneSel.value === "youtube" ? "youtube" : "default";
        const ytSource = String(ytUrlInp.value || "").trim();
        const ytTitle = String(ytTitleInp.value || "").trim();
        if (rtype === "youtube" && !ytSource) {
          setBanner(statusEl, "選擇 YouTube 鈴聲時請貼上 YouTube 影片網址或 11 碼影片 ID。", true);
          return;
        }
        const wasEditId = editingAlarmId;
        const busyText = wasEditId ? "儲存中…" : "新增中…";
        await runBusy(addBtn, busyText, async () => {
          try {
            const payload = {
              time_hhmm: timeHhmm,
              repeat_mask: repSel.value,
              label: lblInp.value,
              ringtone_type: rtype,
              ringtone_source: rtype === "youtube" ? ytSource : "",
              ringtone_title: rtype === "youtube" ? ytTitle : "",
            };
            const url = wasEditId
              ? `/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms/${encodeURIComponent(wasEditId)}`
              : `/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms`;
            const res = await apiJson(url, {
              method: wasEditId ? "PATCH" : "POST",
              body: JSON.stringify(wasEditId ? payload : Object.assign(payload, { enabled: true })),
            });
            resetAlarmForm();
            setBanner(
              statusEl,
              `${wasEditId ? "已更新鬧鐘" : "已新增鬧鐘"}（${timeHhmm}）` + formatPushNote(res)
            );
            await loadForDevice(currentDevid);
          } catch (err) {
            setBanner(statusEl, err.message || (wasEditId ? "更新鬧鐘失敗" : "新增鬧鐘失敗"), true);
          }
        });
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
      if (mqttOfflineNotice && !pushReady) {
        const spanEl = mqttOfflineNotice.querySelector ? mqttOfflineNotice.querySelector("span") : null;
        const targetNotice = spanEl || mqttOfflineNotice;
        targetNotice.textContent = online
          ? "音箱已連線（MQTT :1883），但尚未完成遠端推播訂閱，請稍候幾秒後再點「重新檢查連線」。下方的「勿擾時段」仍可先編輯並儲存。"
          : "音箱目前尚未連上遠端遙控通道，待音箱上線後即可在這裡遙控音量、播放或請它說話。下方的「勿擾時段」仍可先編輯並儲存。";
      }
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
      return { online, subscribed, pushReady };
    }

    if (mqttRefreshBtn) {
      mqttRefreshBtn.addEventListener("click", async () => {
        await runBusy(mqttRefreshBtn, "檢查中…", async () => {
          const devEl = document.getElementById("device-select");
          const targetDevid = currentDevid || (devEl && devEl.value) || "";
          if (!targetDevid) {
            if (mqttStatusEl) {
              setBanner(mqttStatusEl, "尚未選擇任何音箱，請先選擇要檢查的音箱。", true);
            }
            return;
          }
          currentDevid = targetDevid;
          if (mqttStatusEl) setBanner(mqttStatusEl, "");
          try {
            const mRes = await apiJson(
              `/api/portal/devices/${encodeURIComponent(targetDevid)}/mqtt/status`
            );
            const mqtt = (mRes && mRes.mqtt) || { online: false, subscribed: false };
            const state = renderMqttStatus(mqtt);
            if (mqttStatusEl) {
              const seen = mqtt.last_seen_at ? ` · 最近心跳：${mqtt.last_seen_at}` : "";
              if (state.pushReady) {
                setBanner(
                  mqttStatusEl,
                  `遠端連線正常（MQTT :1883 已連線且推播已就緒${seen}），可使用下方遙控功能。`
                );
              } else if (state.online) {
                setBanner(
                  mqttStatusEl,
                  `音箱已連上 MQTT（:1883），但尚未完成推播訂閱（無法接收遠端指令${seen}）。請稍候幾秒後再點「重新檢查連線」。`,
                  true
                );
              } else {
                setBanner(
                  mqttStatusEl,
                  `音箱目前 MQTT 離線（尚未連線至遠端推播服務${seen}），請確認音箱已開機並連網後再按「重新檢查連線」。`,
                  true
                );
              }
            }
            await loadForDevice(targetDevid);
          } catch (err) {
            if (mqttStatusEl) {
              setBanner(mqttStatusEl, mapMqttErr(err, "檢查遠端連線狀態失敗，請稍後再試。"), true);
            }
          }
        });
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
              const infoBox = el("div", "alarm-row-main");
              infoBox.appendChild(
                el(
                  "span",
                  null,
                  `${al.time_hhmm} ${al.repeat_mask || "單次"} ${al.label ? `(${al.label})` : ""} · ${al.enabled ? "啟用" : "停用"}`
                )
              );
              const isYt = al.ringtone_type === "youtube";
              const ytLabel = al.ringtone_title || al.ringtone_video_id || al.ringtone_source || "YouTube";
              infoBox.appendChild(
                el("span", isYt ? "badge badge-byok" : "badge badge-ok", isYt ? `YouTube：${ytLabel}` : "原廠鈴聲")
              );
              row.appendChild(infoBox);
              const acts = el("div", "actions");
              const editBtn = el("button", "btn btn-sm", "編輯");
              editBtn.type = "button";
              editBtn.addEventListener("click", () => {
                const f = document.getElementById("alarm-create-form");
                if (f && typeof f.__enterEditAlarm === "function") f.__enterEditAlarm(al);
              });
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
              acts.appendChild(editBtn);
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
