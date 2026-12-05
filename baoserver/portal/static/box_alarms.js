/* Excel-style per-box alarms table & inline YouTube ringtone preview (A63). */
(function () {
  const REPEAT_PRESETS = [["", "單次"], ["daily", "每天"], ["weekdays", "週一至五"], ["weekends", "週末"]];
  const pad2 = (v) => String(Math.max(0, parseInt(String(v), 10) || 0)).padStart(2, "0");

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function setVisible(node, visible) {
    if (!node) return;
    node.hidden = !visible;
    if (visible) node.classList.remove("hidden");
    else node.classList.add("hidden");
  }

  function mkCtrl(tag, cls, ariaLabel, id, formId, attrs = {}) {
    const node = Object.assign(document.createElement(tag), { className: cls, ...attrs });
    node.setAttribute("aria-label", ariaLabel);
    if (id) node.id = id;
    if (formId) node.setAttribute("form", formId);
    return node;
  }

  function buildTimeCell(hh, mm, hourId, minId, formId, hourAria, minAria) {
    const tdTime = el("td", "col-time"), wrap = el("div", "alarm-cell-time");
    const hourSel = mkCtrl("select", "alarm-cell-select alarm-cell-hour", hourAria, hourId, formId);
    for (let i = 0; i < 24; i += 1) hourSel.appendChild(new Option(pad2(i), pad2(i)));
    hourSel.value = pad2(hh);
    const minSel = mkCtrl("select", "alarm-cell-select alarm-cell-min", minAria, minId, formId);
    for (let i = 0; i < 60; i += 1) minSel.appendChild(new Option(pad2(i), pad2(i)));
    minSel.value = pad2(mm);
    wrap.appendChild(hourSel); wrap.appendChild(el("span", "alarm-cell-colon", ":")); wrap.appendChild(minSel);
    tdTime.appendChild(wrap);
    return { tdTime, hourSel, minSel };
  }

  function buildRepeatSelect(ariaLabel, selectedVal, id, formId) {
    const sel = mkCtrl("select", "alarm-cell-select alarm-cell-rep", ariaLabel, id, formId);
    for (const [val, txt] of REPEAT_PRESETS) sel.appendChild(new Option(txt, val));
    const cur = String(selectedVal || "");
    if (cur && !REPEAT_PRESETS.some(([val]) => val === cur)) sel.appendChild(new Option(cur, cur));
    sel.value = cur;
    return sel;
  }

  function buildRingtoneSelect(id, formId, ariaLabel, val) {
    const sel = mkCtrl("select", "alarm-cell-select alarm-cell-rtype", ariaLabel, id, formId);
    sel.appendChild(new Option("原廠鈴聲", "default"));
    sel.appendChild(new Option("自選 YouTube", "youtube"));
    sel.value = val === "youtube" ? "youtube" : "default";
    return sel;
  }

  globalThis.initBoxAlarms = function initBoxAlarms(ctx) {
    const { alarmsPanel, statusEl, apiJson, setBanner, runBusy, mapMqttErr, formatPushNote, onReload } = ctx;
    let currentDevid = "";

    const formatPreviewError = (err, fallback) => {
      const msg = String((err && err.message) || ""), code = String((err && err.code) || "");
      return (code === "YT_PREVIEW_PROBE_FAILED" || code === "YTLITE_UNAVAILABLE" || (err && err.status === 502 && msg))
        ? (msg || fallback) : mapMqttErr(err, fallback);
    };

    function buildYtCellGroup(ytInp, getTitleFn, onState) {
      const rowWrap = el("div", "alarm-yt-cell-wrap");
      const previewBtn = Object.assign(el("button", "btn btn-sm alarm-yt-preview-btn", "▶ 預聽"), { type: "button", title: "傳送到小豹音箱試聽此 YouTube 音訊" });
      const stopBtn = Object.assign(el("button", "btn btn-sm alarm-yt-stop-btn", "⏹"), { type: "button", title: "停止預聽" });
      rowWrap.appendChild(ytInp); rowWrap.appendChild(previewBtn); rowWrap.appendChild(stopBtn);
      const syncBtns = (isYt) => { previewBtn.disabled = !isYt; stopBtn.disabled = !isYt; setVisible(previewBtn, isYt); setVisible(stopBtn, isYt); };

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
            const res = await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms/preview-ringtone`, {
              method: "POST", body: JSON.stringify({ ringtone_source: src, ringtone_title: typeof getTitleFn === "function" ? getTitleFn() : "" }),
            });
            if (onState) onState("saved", "已送預聽");
            setBanner(statusEl, `已傳送預聽至小豹（${(res && res.video_id) || src}）`);
          } catch (err) {
            if (onState) onState("err", "⚠ 失敗");
            setBanner(statusEl, formatPreviewError(err, "無法傳送 YouTube 預聽至小豹"), true);
          }
        });
      });

      stopBtn.addEventListener("click", () => currentDevid && runBusy(stopBtn, "…", async () => {
        try {
          await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/mqtt/control`, { method: "POST", body: JSON.stringify({ command: "pause" }) });
          if (onState) onState("saved", "已停播");
          setBanner(statusEl, "已送出停止預聽指令至小豹。");
        } catch (err) { if (onState) onState("err", "⚠ 失敗"); setBanner(statusEl, mapMqttErr(err, "停止預聽失敗"), true); }
      }));
      return { rowWrap, syncBtns };
    }

    function buildAlarmSheetRow(al) {
      const tr = el("tr", "alarm-row");
      tr.setAttribute("data-alarm-id", String(al.alarm_id || ""));
      const parts = String(al.time_hhmm || "07:30").split(":");
      const saved = {
        enabled: Boolean(al.enabled), hh: pad2(parts[0] || "07"), mm: pad2(parts[1] || "30"),
        repeat_mask: String(al.repeat_mask || ""), label: String(al.label || ""),
        ringtone_type: al.ringtone_type === "youtube" ? "youtube" : "default",
        ringtone_source: String(al.ringtone_source || al.ringtone_video_id || ""),
        ringtone_title: String(al.ringtone_title || ""),
        cached_offline: Boolean(al.cached_offline),
      };

      const tdEn = el("td", "col-en"), cbEn = mkCtrl("input", "alarm-cell-check", `啟用 ${saved.hh}:${saved.mm} 鬧鐘`, "", "", { type: "checkbox", checked: saved.enabled });
      tdEn.appendChild(cbEn);
      const { tdTime, hourSel, minSel } = buildTimeCell(saved.hh, saved.mm, "", "", "", "鬧鐘小時", "鬧鐘分鐘");
      const tdRep = el("td", "col-rep"), repSel = buildRepeatSelect("重複週期", saved.repeat_mask, "", "");
      tdRep.appendChild(repSel);
      const tdLbl = el("td", "col-lbl"), lblInp = mkCtrl("input", "alarm-cell-input alarm-cell-label", "備註", "", "", { type: "text", placeholder: "（無）", maxLength: 64, value: saved.label });
      tdLbl.appendChild(lblInp);
      const tdRtype = el("td", "col-rtype"), rtypeSel = buildRingtoneSelect("", "", "鬧鈴型態", saved.ringtone_type);
      tdRtype.appendChild(rtypeSel);
      const tdYt = el("td", "col-yt"), ytInp = mkCtrl("input", "alarm-cell-input alarm-cell-yt", "YouTube 連結", "", "", { type: "text" });
      const ytSub = Object.assign(el("div", "alarm-yt-sub hidden"), { hidden: true });
      const cachedBadge = Object.assign(el("span", "badge badge-ok alarm-cached-badge hidden", "✓ 離線"), { hidden: true, title: "已快取至共用媒體庫，可離線快速響鈴" });
      const cellStatus = el("span", "alarm-cell-status is-saved", "✓ 已存");
      cellStatus.setAttribute("aria-live", "polite");

      const setRowState = (kind, labelText) => {
        tr.classList.remove("is-err", "is-pending");
        if (kind === "err") tr.classList.add("is-err");
        else if (kind === "pending") tr.classList.add("is-pending");
        cellStatus.className = "alarm-cell-status" + (kind ? ` is-${kind}` : "");
        cellStatus.textContent = labelText;
      };
      const ytGroup = buildYtCellGroup(ytInp, () => saved.ringtone_title, setRowState);
      tdYt.appendChild(ytGroup.rowWrap); tdYt.appendChild(ytSub); tdYt.appendChild(cachedBadge);
      const tdAct = el("td", "col-act"), actWrap = el("div", "alarm-cell-actions");
      const delBtn = Object.assign(el("button", "btn btn-danger btn-sm alarm-del-btn", "刪除"), { type: "button" });
      actWrap.appendChild(cellStatus); actWrap.appendChild(delBtn); tdAct.appendChild(actWrap);
      for (const td of [tdEn, tdTime, tdRep, tdLbl, tdRtype, tdYt, tdAct]) tr.appendChild(td);

      const syncYtSub = (text, isHint) => {
        ytSub.textContent = text || "";
        setVisible(ytSub, Boolean(text));
        if (text && !isHint) ytInp.title = text; else ytInp.removeAttribute("title");
      };
      const applyRingtoneUi = (rtype, sourceVal, titleVal, cachedFlag = saved.cached_offline) => {
        const isYt = rtype === "youtube";
        ytGroup.syncBtns(isYt); ytInp.disabled = !isYt;
        ytInp.placeholder = isYt ? "貼上連結或 11 碼 ID" : "原廠預設";
        ytInp.value = isYt ? (sourceVal || "") : "";
        syncYtSub(isYt ? (titleVal || "") : "", false);
        setVisible(cachedBadge, isYt && Boolean(cachedFlag));
      };
      applyRingtoneUi(saved.ringtone_type, saved.ringtone_source, saved.ringtone_title, saved.cached_offline);

      let reqSeq = 0, committingLabel = null, committingYtKey = "";
      async function patchRow(fields, rollbackFn) {
        if (!currentDevid) return false;
        const curReq = ++reqSeq;
        setRowState("saving", "儲存中…");
        try {
          const res = await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms/${encodeURIComponent(al.alarm_id)}`, { method: "PATCH", body: JSON.stringify(fields) });
          const updated = (res && res.alarm) || null;
          if (updated && curReq === reqSeq) {
            const p = String(updated.time_hhmm || "07:30").split(":");
            Object.assign(saved, {
              enabled: Boolean(updated.enabled), hh: pad2(p[0] || saved.hh), mm: pad2(p[1] || saved.mm),
              repeat_mask: String(updated.repeat_mask || ""), label: String(updated.label || ""),
              ringtone_type: updated.ringtone_type === "youtube" ? "youtube" : "default",
              ringtone_source: String(updated.ringtone_source || updated.ringtone_video_id || ""),
              ringtone_title: String(updated.ringtone_title || ""),
              cached_offline: Boolean(updated.cached_offline),
            });
            const srcSent = Object.prototype.hasOwnProperty.call(fields, "ringtone_source");
            if (document.activeElement !== ytInp || (srcSent && ytInp.value.trim() === String(fields.ringtone_source || "").trim())) {
              applyRingtoneUi(saved.ringtone_type, saved.ringtone_source, saved.ringtone_title, saved.cached_offline);
            } else if (saved.ringtone_type === "youtube" && saved.ringtone_title) syncYtSub(saved.ringtone_title, false);
          }
          if (curReq === reqSeq) setRowState("saved", "✓ 已存");
          setBanner(statusEl, `已更新鬧鐘（${(updated && updated.time_hhmm) || `${hourSel.value}:${minSel.value}`}）` + formatPushNote(res));
          return true;
        } catch (err) {
          if (typeof rollbackFn === "function") rollbackFn();
          setRowState("err", "⚠ 失敗"); setBanner(statusEl, err.message || "更新鬧鐘失敗", true);
          return false;
        }
      }

      cbEn.addEventListener("change", () => { const prev = saved.enabled; return patchRow({ enabled: Boolean(cbEn.checked) }, () => { cbEn.checked = prev; }); });
      const onTimeChange = () => {
        const prevH = saved.hh, prevM = saved.mm, next = `${pad2(hourSel.value)}:${pad2(minSel.value)}`;
        return next === `${prevH}:${prevM}` ? undefined : patchRow({ time_hhmm: next }, () => { hourSel.value = prevH; minSel.value = prevM; });
      };
      hourSel.addEventListener("change", onTimeChange); minSel.addEventListener("change", onTimeChange);
      repSel.addEventListener("change", () => {
        const prev = saved.repeat_mask, next = String(repSel.value || "");
        return next === prev ? undefined : patchRow({ repeat_mask: next }, () => { repSel.value = prev; });
      });

      async function commitLabel() {
        const nextLbl = String(lblInp.value || "").trim(), prevLbl = saved.label;
        if (nextLbl === prevLbl || committingLabel === nextLbl) return;
        committingLabel = nextLbl;
        try { await patchRow({ label: nextLbl }, () => { lblInp.value = prevLbl; }); }
        finally { if (committingLabel === nextLbl) committingLabel = null; }
      }
      lblInp.addEventListener("change", commitLabel); lblInp.addEventListener("blur", commitLabel);
      lblInp.addEventListener("keydown", async (ev) => {
        if (ev.key === "Enter") { ev.preventDefault(); await commitLabel(); if (typeof lblInp.blur === "function") lblInp.blur(); }
        else if (ev.key === "Escape") { lblInp.value = saved.label; if (typeof lblInp.blur === "function") lblInp.blur(); }
      });

      async function commitYtUrl() {
        if (rtypeSel.value !== "youtube") return;
        const nextSrc = String(ytInp.value || "").trim();
        if (!nextSrc) { setRowState("pending", "待貼連結"); syncYtSub("按 Enter 或離開欄位儲存", true); return; }
        const key = `youtube|${nextSrc}`;
        if ((saved.ringtone_type === "youtube" && nextSrc === saved.ringtone_source) || committingYtKey === key) { setRowState("saved", "✓ 已存"); return; }
        committingYtKey = key;
        try { if (await patchRow({ ringtone_type: "youtube", ringtone_source: nextSrc })) syncYtSub(saved.ringtone_title || "", false); }
        finally { if (committingYtKey === key) committingYtKey = ""; }
      }

      rtypeSel.addEventListener("change", () => {
        if (rtypeSel.value === "default") {
          committingYtKey = ""; applyRingtoneUi("default", "", "");
          if (saved.ringtone_type === "default") { setRowState("saved", "✓ 已存"); return undefined; }
          return patchRow({ ringtone_type: "default", ringtone_source: "", ringtone_title: "" }, () => {
            rtypeSel.value = saved.ringtone_type; applyRingtoneUi(saved.ringtone_type, saved.ringtone_source, saved.ringtone_title);
          });
        }
        ytGroup.syncBtns(true); ytInp.disabled = false; ytInp.placeholder = "貼上連結或 11 碼 ID";
        if (!String(ytInp.value || "").trim()) {
          setRowState("pending", "待貼連結"); syncYtSub("按 Enter 或離開欄位儲存", true);
          if (typeof ytInp.focus === "function") ytInp.focus();
          if (typeof ytInp.select === "function") ytInp.select();
          return undefined;
        }
        return commitYtUrl();
      });

      ytInp.addEventListener("input", () => { if (tr.classList.contains("is-err")) { setRowState("pending", "待儲存"); syncYtSub("按 Enter 或離開欄位儲存", true); } });
      ytInp.addEventListener("change", commitYtUrl); ytInp.addEventListener("blur", commitYtUrl);
      ytInp.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") { ev.preventDefault(); return commitYtUrl(); }
        if (ev.key === "Escape") {
          committingYtKey = ""; rtypeSel.value = saved.ringtone_type;
          applyRingtoneUi(saved.ringtone_type, saved.ringtone_source, saved.ringtone_title);
          setRowState("saved", "✓ 已存"); if (typeof ytInp.blur === "function") ytInp.blur();
        }
        return undefined;
      });
      delBtn.addEventListener("click", () => runBusy(delBtn, "刪除中…", async () => {
        try {
          const res = await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms/${encodeURIComponent(al.alarm_id)}`, { method: "DELETE" });
          setBanner(statusEl, "已刪除鬧鐘" + formatPushNote(res));
          if (typeof onReload === "function") await onReload(currentDevid);
        } catch (err) { setBanner(statusEl, err.message || "刪除鬧鐘失敗", true); }
      }));
      return tr;
    }

    function buildAlarmScaffold() {
      alarmsPanel.replaceChildren();
      alarmsPanel.appendChild(el("h3", null, "本機鬧鐘"));
      alarmsPanel.appendChild(el("p", "muted alarm-sheet-hint", "直接在表格儲存格內修改時間、重複、備註、鬧鈴型態或 YouTube 連結即可原地儲存；切換「自選 YouTube」後請於右側貼上連結。"));
      const form = Object.assign(el("form", "alarm-create-form"), { id: "alarm-create-form" });
      const wrap = Object.assign(el("div", "alarm-sheet-wrap section-gap-sm"), { id: "box-alarms-list" });
      const table = el("table", "alarm-sheet"), thead = document.createElement("thead"), hdrRow = document.createElement("tr");
      for (const [cls, txt] of [["col-en", "啟用"], ["col-time", "時間"], ["col-rep", "重複"], ["col-lbl", "備註"], ["col-rtype", "鬧鈴型態"], ["col-yt", "YouTube 連結"], ["col-act", "操作"]]) {
        hdrRow.appendChild(el("th", cls, txt));
      }
      thead.appendChild(hdrRow);
      const tbody = Object.assign(document.createElement("tbody"), { id: "box-alarms-tbody" });
      const tfoot = document.createElement("tfoot"), addRow = el("tr", "alarm-add-row");
      const tdAddEn = el("td", "col-en"); tdAddEn.appendChild(Object.assign(el("span", "alarm-add-marker", "＋"), { title: "新增一列鬧鐘" }));
      const { tdTime: tdAddTime, hourSel, minSel } = buildTimeCell("07", "30", "alarm-hour", "alarm-min", "alarm-create-form", "新增鬧鐘小時", "新增鬧鐘分鐘");
      const tdAddRep = el("td", "col-rep"), repSel = buildRepeatSelect("新增重複週期", "", "alarm-repeat", "alarm-create-form");
      tdAddRep.appendChild(repSel);
      const tdAddLbl = el("td", "col-lbl"), lblInp = mkCtrl("input", "alarm-cell-input alarm-cell-label", "新增備註", "alarm-label", "alarm-create-form", { type: "text", placeholder: "備註（選填）", maxLength: 64 });
      tdAddLbl.appendChild(lblInp);
      const tdAddRtype = el("td", "col-rtype"), ringtoneSel = buildRingtoneSelect("alarm-ringtone-type", "alarm-create-form", "新增鬧鈴型態", "default");
      tdAddRtype.appendChild(ringtoneSel);
      const tdAddYt = el("td", "col-yt"), ytUrlInp = mkCtrl("input", "alarm-cell-input alarm-cell-yt", "新增 YouTube 連結", "alarm-yt-url", "alarm-create-form", { type: "text", placeholder: "原廠預設", disabled: true });
      const addYtGroup = buildYtCellGroup(ytUrlInp, () => "", null);
      tdAddYt.appendChild(addYtGroup.rowWrap);
      const tdAddAct = el("td", "col-act"), addActs = el("div", "alarm-cell-actions");
      const addBtn = Object.assign(el("button", "btn btn-sm btn-primary", "+ 新增"), { id: "alarm-submit-btn", type: "submit" });
      addBtn.setAttribute("form", "alarm-create-form"); addActs.appendChild(addBtn); tdAddAct.appendChild(addActs);
      for (const td of [tdAddEn, tdAddTime, tdAddRep, tdAddLbl, tdAddRtype, tdAddYt, tdAddAct]) addRow.appendChild(td);
      tfoot.appendChild(addRow); table.appendChild(thead); table.appendChild(tbody); table.appendChild(tfoot);
      wrap.appendChild(table); alarmsPanel.appendChild(form); alarmsPanel.appendChild(wrap);

      const syncAddRingtone = (focusUrl) => {
        const isYt = ringtoneSel.value === "youtube";
        addYtGroup.syncBtns(isYt); ytUrlInp.disabled = !isYt; ytUrlInp.required = isYt;
        ytUrlInp.placeholder = isYt ? "貼上連結或 11 碼 ID" : "原廠預設";
        if (!isYt) ytUrlInp.value = ""; else if (focusUrl && typeof ytUrlInp.focus === "function") ytUrlInp.focus();
      };
      ringtoneSel.addEventListener("change", () => syncAddRingtone(true));
      syncAddRingtone(false);

      let creating = false;
      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        if (!currentDevid || creating) return;
        const timeHhmm = `${pad2(hourSel.value)}:${pad2(minSel.value)}`, rtype = ringtoneSel.value === "youtube" ? "youtube" : "default", ytSource = String(ytUrlInp.value || "").trim();
        if (rtype === "youtube" && !ytSource) {
          setBanner(statusEl, "選擇 YouTube 鈴聲時請貼上 YouTube 影片網址或 11 碼影片 ID。", true);
          if (typeof ytUrlInp.focus === "function") ytUrlInp.focus(); return;
        }
        creating = true;
        try {
          await runBusy(addBtn, "新增中…", async () => {
            try {
              const res = await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms`, {
                method: "POST", body: JSON.stringify({ time_hhmm: timeHhmm, repeat_mask: repSel.value, label: lblInp.value, enabled: true, ringtone_type: rtype, ringtone_source: rtype === "youtube" ? ytSource : "", ringtone_title: "" }),
              });
              lblInp.value = ""; repSel.value = ""; ringtoneSel.value = "default"; syncAddRingtone(false);
              setBanner(statusEl, `已新增鬧鐘（${timeHhmm}）` + formatPushNote(res));
              if (typeof onReload === "function") await onReload(currentDevid);
            } catch (err) { setBanner(statusEl, err.message || "新增鬧鐘失敗", true); }
          });
        } finally { creating = false; }
      });
    }

    buildAlarmScaffold();
    return {
      setDevid(devid) { currentDevid = devid || ""; },
      renderAlarms(alarms) {
        const tbody = document.getElementById("box-alarms-tbody");
        if (!tbody) return;
        tbody.replaceChildren();
        const items = Array.isArray(alarms) ? alarms : [];
        if (!items.length) {
          const emptyTr = el("tr", "alarm-empty-row"), emptyTd = el("td", "muted", "尚未設定鬧鐘，請直接在下方最後一列輸入後按「+ 新增」。");
          emptyTd.colSpan = 7; emptyTd.setAttribute("colspan", "7"); emptyTr.appendChild(emptyTd); tbody.appendChild(emptyTr);
          return;
        }
        for (const al of items) tbody.appendChild(buildAlarmSheetRow(al));
      },
    };
  };
})();
