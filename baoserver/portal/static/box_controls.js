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

    function populateUnitOptions(sel, maxVal, selectedVal) {
      for (let i = 0; i < maxVal; i += 1) {
        const v = pad2(i);
        sel.appendChild(new Option(v, v));
      }
      sel.value = pad2(selectedVal);
    }

    function populateRepeatOptions(sel, selectedVal) {
      const presets = [
        ["", "單次"],
        ["daily", "每天"],
        ["weekdays", "週一至五"],
        ["weekends", "週末"],
      ];
      for (const [val, txt] of presets) sel.appendChild(new Option(txt, val));
      const cur = String(selectedVal || "");
      if (cur && !presets.some(([val]) => val === cur)) sel.appendChild(new Option(cur, cur));
      sel.value = cur;
    }

    function mkSheetSelect(cls, ariaLabel, id, formId) {
      const sel = document.createElement("select");
      sel.className = cls;
      sel.setAttribute("aria-label", ariaLabel);
      if (id) sel.id = id;
      if (formId) sel.setAttribute("form", formId);
      return sel;
    }

    function mkSheetInput(cls, ariaLabel, placeholder, maxLen, id, formId) {
      const inp = document.createElement("input");
      inp.type = "text";
      inp.className = cls;
      inp.setAttribute("aria-label", ariaLabel);
      if (placeholder) inp.placeholder = placeholder;
      if (maxLen) inp.maxLength = maxLen;
      if (id) inp.id = id;
      if (formId) inp.setAttribute("form", formId);
      return inp;
    }

    function buildTimeCell(hh, mm, hourId, minId, formId, hourAria, minAria) {
      const tdTime = el("td", "col-time");
      const timeWrap = el("div", "alarm-cell-time");
      const hourSel = mkSheetSelect("alarm-cell-select alarm-cell-hour", hourAria, hourId, formId);
      populateUnitOptions(hourSel, 24, hh);
      const minSel = mkSheetSelect("alarm-cell-select alarm-cell-min", minAria, minId, formId);
      populateUnitOptions(minSel, 60, mm);
      timeWrap.appendChild(hourSel);
      timeWrap.appendChild(el("span", "alarm-cell-colon", ":"));
      timeWrap.appendChild(minSel);
      tdTime.appendChild(timeWrap);
      return { tdTime, hourSel, minSel };
    }

    function buildRingtoneSelect(id, formId, ariaLabel, val) {
      const sel = mkSheetSelect("alarm-cell-select alarm-cell-rtype", ariaLabel, id, formId);
      sel.appendChild(new Option("原廠鈴聲", "default"));
      sel.appendChild(new Option("自選 YouTube", "youtube"));
      sel.value = val === "youtube" ? "youtube" : "default";
      return sel;
    }

    function formatPreviewError(err, fallback) {
      const msg = String((err && err.message) || "");
      const code = String((err && err.code) || "");
      if (code === "YT_PREVIEW_PROBE_FAILED" || code === "YTLITE_UNAVAILABLE" || (err && err.status === 502 && msg)) {
        return msg || fallback;
      }
      return mapMqttErr(err, fallback);
    }

    function buildYtCellGroup(ytInp, getTitleFn, onState) {
      const rowWrap = el("div", "alarm-yt-cell-wrap");
      const previewBtn = el("button", "btn btn-sm alarm-yt-preview-btn", "▶ 預聽");
      previewBtn.type = "button";
      previewBtn.title = "傳送到小豹音箱試聽此 YouTube 音訊";
      const stopBtn = el("button", "btn btn-sm alarm-yt-stop-btn", "⏹");
      stopBtn.type = "button";
      stopBtn.title = "停止預聽";
      rowWrap.appendChild(ytInp);
      rowWrap.appendChild(previewBtn);
      rowWrap.appendChild(stopBtn);

      function syncBtns(isYt) {
        previewBtn.disabled = !isYt;
        stopBtn.disabled = !isYt;
        setElVisible(previewBtn, isYt);
        setElVisible(stopBtn, isYt);
      }

      previewBtn.addEventListener("click", async () => {
        if (!currentDevid) return;
        const src = String(ytInp.value || "").trim();
        if (!src) {
          if (onState) onState("pending", "待貼連結");
          setBanner(statusEl, "請先貼上 YouTube 連結或 11 碼影片 ID 再預聽。", true);
          if (typeof ytInp.focus === "function") ytInp.focus();
          return;
        }
        await runBusy(previewBtn, "送出中…", async () => {
          try {
            if (onState) onState("saving", "送出中…");
            const res = await apiJson(
              `/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms/preview-ringtone`,
              {
                method: "POST",
                body: JSON.stringify({
                  ringtone_source: src,
                  ringtone_title: typeof getTitleFn === "function" ? getTitleFn() : "",
                }),
              }
            );
            if (onState) onState("saved", "已送預聽");
            setBanner(statusEl, `已傳送預聽至小豹（${(res && res.video_id) || src}）`);
          } catch (err) {
            if (onState) onState("err", "⚠ 失敗");
            setBanner(statusEl, formatPreviewError(err, "無法傳送 YouTube 預聽至小豹"), true);
          }
        });
      });

      stopBtn.addEventListener("click", async () => {
        if (!currentDevid) return;
        await runBusy(stopBtn, "…", async () => {
          try {
            await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/mqtt/control`, {
              method: "POST",
              body: JSON.stringify({ command: "pause" }),
            });
            if (onState) onState("saved", "已停播");
            setBanner(statusEl, "已送出停止預聽指令至小豹。");
          } catch (err) {
            if (onState) onState("err", "⚠ 失敗");
            setBanner(statusEl, mapMqttErr(err, "停止預聽失敗"), true);
          }
        });
      });

      return { rowWrap, previewBtn, stopBtn, syncBtns };
    }

    function buildAlarmSheetRow(al) {
      const tr = el("tr", "alarm-row");
      tr.setAttribute("data-alarm-id", String(al.alarm_id || ""));
      const parts = String(al.time_hhmm || "07:30").split(":");
      const saved = {
        enabled: Boolean(al.enabled),
        hh: pad2(parts[0] || "07"),
        mm: pad2(parts[1] || "30"),
        repeat_mask: String(al.repeat_mask || ""),
        label: String(al.label || ""),
        ringtone_type: al.ringtone_type === "youtube" ? "youtube" : "default",
        ringtone_source: String(al.ringtone_source || al.ringtone_video_id || ""),
        ringtone_title: String(al.ringtone_title || ""),
      };

      const tdEn = el("td", "col-en");
      const cbEn = document.createElement("input");
      cbEn.type = "checkbox";
      cbEn.className = "alarm-cell-check";
      cbEn.checked = saved.enabled;
      cbEn.setAttribute("aria-label", `啟用 ${saved.hh}:${saved.mm} 鬧鐘`);
      tdEn.appendChild(cbEn);

      const { tdTime, hourSel, minSel } = buildTimeCell(saved.hh, saved.mm, "", "", "", "鬧鐘小時", "鬧鐘分鐘");

      const tdRep = el("td", "col-rep");
      const repSel = mkSheetSelect("alarm-cell-select alarm-cell-rep", "重複週期", "", "");
      populateRepeatOptions(repSel, saved.repeat_mask);
      tdRep.appendChild(repSel);

      const tdLbl = el("td", "col-lbl");
      const lblInp = mkSheetInput("alarm-cell-input alarm-cell-label", "備註", "（無）", 64, "", "");
      lblInp.value = saved.label;
      tdLbl.appendChild(lblInp);

      const tdRtype = el("td", "col-rtype");
      const rtypeSel = buildRingtoneSelect("", "", "鬧鈴型態", saved.ringtone_type);
      tdRtype.appendChild(rtypeSel);

      const tdYt = el("td", "col-yt");
      const ytInp = mkSheetInput("alarm-cell-input alarm-cell-yt", "YouTube 連結", "", 0, "", "");
      const ytSub = el("div", "alarm-yt-sub hidden");
      ytSub.hidden = true;
      function setRowState(kind, labelText) {
        tr.classList.remove("is-err", "is-pending");
        if (kind === "err") tr.classList.add("is-err");
        else if (kind === "pending") tr.classList.add("is-pending");
        cellStatus.className = "alarm-cell-status" + (kind ? ` is-${kind}` : "");
        cellStatus.textContent = labelText;
      }
      const ytGroup = buildYtCellGroup(ytInp, () => saved.ringtone_title, setRowState);
      tdYt.appendChild(ytGroup.rowWrap);
      tdYt.appendChild(ytSub);

      const tdAct = el("td", "col-act");
      const actWrap = el("div", "alarm-cell-actions");
      const cellStatus = el("span", "alarm-cell-status is-saved", "✓ 已存");
      cellStatus.setAttribute("aria-live", "polite");
      const delBtn = el("button", "btn btn-danger btn-sm alarm-del-btn", "刪除");
      delBtn.type = "button";
      actWrap.appendChild(cellStatus);
      actWrap.appendChild(delBtn);
      tdAct.appendChild(actWrap);

      for (const td of [tdEn, tdTime, tdRep, tdLbl, tdRtype, tdYt, tdAct]) tr.appendChild(td);

      function syncYtSub(text, isHint) {
        if (text) {
          ytSub.textContent = text;
          setElVisible(ytSub, true);
          if (!isHint) ytInp.title = text;
          else ytInp.removeAttribute("title");
        } else {
          ytSub.textContent = "";
          setElVisible(ytSub, false);
          ytInp.removeAttribute("title");
        }
      }

      function applyRingtoneUi(rtype, sourceVal, titleVal) {
        const isYt = rtype === "youtube";
        ytGroup.syncBtns(isYt);
        if (isYt) {
          ytInp.disabled = false;
          ytInp.placeholder = "貼上連結或 11 碼 ID";
          ytInp.value = sourceVal || "";
          syncYtSub(titleVal || "", false);
        } else {
          ytInp.disabled = true;
          ytInp.placeholder = "原廠預設";
          ytInp.value = "";
          syncYtSub("", false);
        }
      }

      applyRingtoneUi(saved.ringtone_type, saved.ringtone_source, saved.ringtone_title);

      let reqSeq = 0;
      let committingLabel = null;
      let committingYtKey = "";

      async function patchRow(fields, rollbackFn) {
        if (!currentDevid) return false;
        const curReq = ++reqSeq;
        setRowState("saving", "儲存中…");
        try {
          const res = await apiJson(
            `/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms/${encodeURIComponent(al.alarm_id)}`,
            { method: "PATCH", body: JSON.stringify(fields) }
          );
          const updated = (res && res.alarm) || null;
          if (updated && curReq === reqSeq) {
            const p = String(updated.time_hhmm || "07:30").split(":");
            saved.enabled = Boolean(updated.enabled);
            saved.hh = pad2(p[0] || saved.hh);
            saved.mm = pad2(p[1] || saved.mm);
            saved.repeat_mask = String(updated.repeat_mask || "");
            saved.label = String(updated.label || "");
            saved.ringtone_type = updated.ringtone_type === "youtube" ? "youtube" : "default";
            saved.ringtone_source = String(updated.ringtone_source || updated.ringtone_video_id || "");
            saved.ringtone_title = String(updated.ringtone_title || "");
            const srcSent = Object.prototype.hasOwnProperty.call(fields, "ringtone_source");
            if (document.activeElement !== ytInp || (srcSent && ytInp.value.trim() === String(fields.ringtone_source || "").trim())) {
              applyRingtoneUi(saved.ringtone_type, saved.ringtone_source, saved.ringtone_title);
            } else if (saved.ringtone_type === "youtube" && saved.ringtone_title) {
              syncYtSub(saved.ringtone_title, false);
            }
          }
          if (curReq === reqSeq) setRowState("saved", "✓ 已存");
          const showTime = (updated && updated.time_hhmm) || `${hourSel.value}:${minSel.value}`;
          setBanner(statusEl, `已更新鬧鐘（${showTime}）` + formatPushNote(res));
          return true;
        } catch (err) {
          if (typeof rollbackFn === "function") rollbackFn();
          setRowState("err", "⚠ 失敗");
          setBanner(statusEl, err.message || "更新鬧鐘失敗", true);
          return false;
        }
      }

      cbEn.addEventListener("change", () => {
        const prevEn = saved.enabled;
        const nextEn = Boolean(cbEn.checked);
        return patchRow({ enabled: nextEn }, () => {
          cbEn.checked = prevEn;
        });
      });

      function onTimeChange() {
        const prevH = saved.hh;
        const prevM = saved.mm;
        const nextTime = `${pad2(hourSel.value)}:${pad2(minSel.value)}`;
        if (nextTime === `${prevH}:${prevM}`) return undefined;
        return patchRow({ time_hhmm: nextTime }, () => {
          hourSel.value = prevH;
          minSel.value = prevM;
        });
      }
      hourSel.addEventListener("change", onTimeChange);
      minSel.addEventListener("change", onTimeChange);

      repSel.addEventListener("change", () => {
        const prevRep = saved.repeat_mask;
        const nextRep = String(repSel.value || "");
        if (nextRep === prevRep) return undefined;
        return patchRow({ repeat_mask: nextRep }, () => {
          repSel.value = prevRep;
        });
      });

      async function commitLabel() {
        const nextLbl = String(lblInp.value || "").trim();
        if (nextLbl === saved.label || committingLabel === nextLbl) return;
        const prevLbl = saved.label;
        committingLabel = nextLbl;
        try {
          await patchRow({ label: nextLbl }, () => {
            lblInp.value = prevLbl;
          });
        } finally {
          if (committingLabel === nextLbl) committingLabel = null;
        }
      }
      lblInp.addEventListener("change", commitLabel);
      lblInp.addEventListener("blur", commitLabel);
      lblInp.addEventListener("keydown", async (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          await commitLabel();
          if (typeof lblInp.blur === "function") lblInp.blur();
        } else if (ev.key === "Escape") {
          lblInp.value = saved.label;
          if (typeof lblInp.blur === "function") lblInp.blur();
        }
      });

      async function commitYtUrl() {
        if (rtypeSel.value !== "youtube") return;
        const nextSrc = String(ytInp.value || "").trim();
        if (!nextSrc) {
          setRowState("pending", "待貼連結");
          syncYtSub("按 Enter 或離開欄位儲存", true);
          return;
        }
        const key = `youtube|${nextSrc}`;
        if ((saved.ringtone_type === "youtube" && nextSrc === saved.ringtone_source) || committingYtKey === key) {
          setRowState("saved", "✓ 已存");
          return;
        }
        committingYtKey = key;
        try {
          const ok = await patchRow({ ringtone_type: "youtube", ringtone_source: nextSrc });
          if (ok) syncYtSub(saved.ringtone_title || "", false);
        } finally {
          if (committingYtKey === key) committingYtKey = "";
        }
      }

      rtypeSel.addEventListener("change", () => {
        if (rtypeSel.value === "default") {
          committingYtKey = "";
          applyRingtoneUi("default", "", "");
          if (saved.ringtone_type === "default") {
            setRowState("saved", "✓ 已存");
            return undefined;
          }
          return patchRow({ ringtone_type: "default", ringtone_source: "", ringtone_title: "" }, () => {
            rtypeSel.value = saved.ringtone_type;
            applyRingtoneUi(saved.ringtone_type, saved.ringtone_source, saved.ringtone_title);
          });
        }
        ytGroup.syncBtns(true);
        ytInp.disabled = false;
        ytInp.placeholder = "貼上連結或 11 碼 ID";
        if (!String(ytInp.value || "").trim()) {
          setRowState("pending", "待貼連結");
          syncYtSub("按 Enter 或離開欄位儲存", true);
          if (typeof ytInp.focus === "function") ytInp.focus();
          if (typeof ytInp.select === "function") ytInp.select();
          return undefined;
        }
        return commitYtUrl();
      });

      ytInp.addEventListener("input", () => {
        if (tr.classList.contains("is-err")) {
          setRowState("pending", "待儲存");
          syncYtSub("按 Enter 或離開欄位儲存", true);
        }
      });
      ytInp.addEventListener("change", commitYtUrl);
      ytInp.addEventListener("blur", commitYtUrl);
      ytInp.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          return commitYtUrl();
        } else if (ev.key === "Escape") {
          committingYtKey = "";
          rtypeSel.value = saved.ringtone_type;
          applyRingtoneUi(saved.ringtone_type, saved.ringtone_source, saved.ringtone_title);
          setRowState("saved", "✓ 已存");
          if (typeof ytInp.blur === "function") ytInp.blur();
        }
        return undefined;
      });

      delBtn.addEventListener("click", async () => {
        await runBusy(delBtn, "刪除中…", async () => {
          try {
            const res = await apiJson(
              `/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms/${encodeURIComponent(al.alarm_id)}`,
              { method: "DELETE" }
            );
            setBanner(statusEl, "已刪除鬧鐘" + formatPushNote(res));
            await loadForDevice(currentDevid);
          } catch (err) {
            setBanner(statusEl, err.message || "刪除鬧鐘失敗", true);
          }
        });
      });

      return tr;
    }

    function buildAlarmScaffold() {
      alarmsPanel.replaceChildren();
      alarmsPanel.appendChild(el("h3", null, "本機鬧鐘"));
      alarmsPanel.appendChild(
        el(
          "p",
          "muted alarm-sheet-hint",
          "直接在表格儲存格內修改時間、重複、備註、鬧鈴型態或 YouTube 連結即可原地儲存；切換「自選 YouTube」後請於右側貼上連結。"
        )
      );

      const form = el("form", "alarm-create-form");
      form.id = "alarm-create-form";
      const wrap = el("div", "alarm-sheet-wrap section-gap-sm");
      wrap.id = "box-alarms-list";
      const table = el("table", "alarm-sheet");

      const thead = document.createElement("thead");
      const hdrRow = document.createElement("tr");
      for (const [cls, txt] of [
        ["col-en", "啟用"],
        ["col-time", "時間"],
        ["col-rep", "重複"],
        ["col-lbl", "備註"],
        ["col-rtype", "鬧鈴型態"],
        ["col-yt", "YouTube 連結"],
        ["col-act", "操作"],
      ]) {
        hdrRow.appendChild(el("th", cls, txt));
      }
      thead.appendChild(hdrRow);

      const tbody = document.createElement("tbody");
      tbody.id = "box-alarms-tbody";

      const tfoot = document.createElement("tfoot");
      const addRow = el("tr", "alarm-add-row");

      const tdAddEn = el("td", "col-en");
      const addMarker = el("span", "alarm-add-marker", "＋");
      addMarker.title = "新增一列鬧鐘";
      tdAddEn.appendChild(addMarker);

      const { tdTime: tdAddTime, hourSel, minSel } = buildTimeCell(
        "07", "30", "alarm-hour", "alarm-min", "alarm-create-form", "新增鬧鐘小時", "新增鬧鐘分鐘"
      );

      const tdAddRep = el("td", "col-rep");
      const repSel = mkSheetSelect("alarm-cell-select alarm-cell-rep", "新增重複週期", "alarm-repeat", "alarm-create-form");
      populateRepeatOptions(repSel, "");
      tdAddRep.appendChild(repSel);

      const tdAddLbl = el("td", "col-lbl");
      const lblInp = mkSheetInput("alarm-cell-input alarm-cell-label", "新增備註", "備註（選填）", 64, "alarm-label", "alarm-create-form");
      tdAddLbl.appendChild(lblInp);

      const tdAddRtype = el("td", "col-rtype");
      const ringtoneSel = buildRingtoneSelect("alarm-ringtone-type", "alarm-create-form", "新增鬧鈴型態", "default");
      tdAddRtype.appendChild(ringtoneSel);

      const tdAddYt = el("td", "col-yt");
      const ytUrlInp = mkSheetInput("alarm-cell-input alarm-cell-yt", "新增 YouTube 連結", "原廠預設", 0, "alarm-yt-url", "alarm-create-form");
      ytUrlInp.disabled = true;
      const addYtGroup = buildYtCellGroup(ytUrlInp, () => "", null);
      tdAddYt.appendChild(addYtGroup.rowWrap);

      const tdAddAct = el("td", "col-act");
      const addActs = el("div", "alarm-cell-actions");
      const addBtn = el("button", "btn btn-sm btn-primary", "+ 新增");
      addBtn.id = "alarm-submit-btn";
      addBtn.type = "submit";
      addBtn.setAttribute("form", "alarm-create-form");
      addActs.appendChild(addBtn);
      tdAddAct.appendChild(addActs);

      for (const td of [tdAddEn, tdAddTime, tdAddRep, tdAddLbl, tdAddRtype, tdAddYt, tdAddAct]) addRow.appendChild(td);
      tfoot.appendChild(addRow);

      table.appendChild(thead);
      table.appendChild(tbody);
      table.appendChild(tfoot);
      wrap.appendChild(table);
      alarmsPanel.appendChild(form);
      alarmsPanel.appendChild(wrap);

      function syncAddRingtone(focusUrl) {
        const isYt = ringtoneSel.value === "youtube";
        addYtGroup.syncBtns(isYt);
        ytUrlInp.disabled = !isYt;
        ytUrlInp.required = isYt;
        ytUrlInp.placeholder = isYt ? "貼上連結或 11 碼 ID" : "原廠預設";
        if (!isYt) {
          ytUrlInp.value = "";
        } else if (focusUrl && typeof ytUrlInp.focus === "function") {
          ytUrlInp.focus();
        }
      }

      ringtoneSel.addEventListener("change", () => syncAddRingtone(true));
      syncAddRingtone(false);

      let creatingAlarm = false;
      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        if (!currentDevid || creatingAlarm) return;
        const timeHhmm = `${pad2(hourSel.value)}:${pad2(minSel.value)}`;
        const rtype = ringtoneSel.value === "youtube" ? "youtube" : "default";
        const ytSource = String(ytUrlInp.value || "").trim();
        if (rtype === "youtube" && !ytSource) {
          setBanner(statusEl, "選擇 YouTube 鈴聲時請貼上 YouTube 影片網址或 11 碼影片 ID。", true);
          if (typeof ytUrlInp.focus === "function") ytUrlInp.focus();
          return;
        }
        creatingAlarm = true;
        try {
          await runBusy(addBtn, "新增中…", async () => {
            try {
              const res = await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms`, {
                method: "POST",
                body: JSON.stringify({
                  time_hhmm: timeHhmm,
                  repeat_mask: repSel.value,
                  label: lblInp.value,
                  enabled: true,
                  ringtone_type: rtype,
                  ringtone_source: rtype === "youtube" ? ytSource : "",
                  ringtone_title: "",
                }),
              });
              lblInp.value = "";
              repSel.value = "";
              ringtoneSel.value = "default";
              syncAddRingtone(false);
              setBanner(statusEl, `已新增鬧鐘（${timeHhmm}）` + formatPushNote(res));
              await loadForDevice(currentDevid);
            } catch (err) {
              setBanner(statusEl, err.message || "新增鬧鐘失敗", true);
            }
          });
        } finally {
          creatingAlarm = false;
        }
      });
    }

    function buildTimerScaffold() {
      timersPanel.replaceChildren();
      timersPanel.appendChild(el("h3", null, "倒數計時器"));
      const form = el("form", "actions section-gap-sm");
      const secInp = Object.assign(document.createElement("input"), { type: "number", min: "1", max: "86400", value: "300", required: true });
      const lblInp = Object.assign(document.createElement("input"), { type: "text", placeholder: "計時用途（例如：泡麵 5 分鐘）", maxLength: 64 });
      const addBtn = Object.assign(el("button", "btn btn-sm btn-primary", "啟動計時（秒）"), { type: "submit" });
      for (const ch of [secInp, lblInp, addBtn]) form.appendChild(ch);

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
      const subscribed = mqtt && Object.prototype.hasOwnProperty.call(mqtt, "subscribed") ? Boolean(mqtt.subscribed) : online;
      const pushReady = online && subscribed;
      setElVisible(mqttPanel, pushReady);
      setElVisible(mqttOfflineNotice, !pushReady);
      if (mqttOfflineNotice && !pushReady) {
        const spanEl = mqttOfflineNotice.querySelector ? mqttOfflineNotice.querySelector("span") : null;
        (spanEl || mqttOfflineNotice).textContent = online
          ? "音箱已連線（MQTT :1883），但尚未完成遠端推播訂閱，請稍候幾秒後再點「重新檢查連線」。下方「鬧鐘與勿擾」分頁仍可先編輯並儲存。"
          : "音箱目前尚未連上遠端遙控通道，待音箱上線後即可在這裡遙控音量、播放或請它說話。下方「鬧鐘與勿擾」分頁仍可先編輯並儲存。";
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
        const alTbody = document.getElementById("box-alarms-tbody");
        const tmList = document.getElementById("box-timers-list");
        if (alTbody) {
          alTbody.replaceChildren();
          const alarms = aRes.alarms || [];
          if (!alarms.length) {
            const emptyTr = el("tr", "alarm-empty-row");
            const emptyTd = el("td", "muted", "尚未設定鬧鐘，請直接在下方最後一列輸入後按「+ 新增」。");
            emptyTd.colSpan = 7;
            emptyTd.setAttribute("colspan", "7");
            emptyTr.appendChild(emptyTd);
            alTbody.appendChild(emptyTr);
          } else {
            for (const al of alarms) alTbody.appendChild(buildAlarmSheetRow(al));
          }
        }
        if (tmList) {
          tmList.replaceChildren();
          const timers = tRes.timers || [];
          if (!timers.length) tmList.appendChild(el("p", "muted", "目前無進行中或歷史計時器。"));
          for (const tm of timers) {
            const row = el("div", "cred-item");
            row.appendChild(el("span", null, `${tm.duration_sec}s · ${tm.status} · ${tm.label || "計時"} (${tm.fire_at})`));
            if (tm.status === "armed") {
              const canBtn = Object.assign(el("button", "btn btn-danger btn-sm", "取消"), { type: "button" });
              canBtn.addEventListener("click", async () => {
                await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/timers/${encodeURIComponent(tm.timer_id)}`, { method: "DELETE" });
                await loadForDevice(currentDevid);
              });
              row.appendChild(canBtn);
            }
            tmList.appendChild(row);
          }
        }
      } catch (err) {
        setBanner(statusEl, err.message || "載入鬧鐘與計時器失敗", true);
      }
    }

    return { loadForDevice };
  };
})();
