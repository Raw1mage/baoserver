/* Excel-style per-box alarms table & inline YouTube ringtone preview toggle (A63). */
(function () {
  const SVG_NS = "http://www.w3.org/2000/svg";
  const REPEAT_PRESETS = [["", "單次"], ["daily", "每天"], ["weekdays", "週一至五"], ["weekends", "週末"]];
  const pad2 = (v) => String(Math.max(0, parseInt(String(v), 10) || 0)).padStart(2, "0");

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function svgIcon(paths, size = 14, strokeMode = false) {
    const api = globalThis.BaoPortalIcons;
    if (api && typeof api.createIcon === "function" && strokeMode && paths.length >= 4) return api.createIcon("trash", size);
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("width", String(size)); svg.setAttribute("height", String(size)); svg.setAttribute("aria-hidden", "true");
    if (strokeMode) for (const [k, v] of [["fill", "none"], ["stroke", "currentColor"], ["stroke-width", "2"], ["stroke-linecap", "round"], ["stroke-linejoin", "round"]]) svg.setAttribute(k, v);
    else svg.setAttribute("fill", "currentColor");
    for (const d of paths) { const p = document.createElementNS(SVG_NS, "path"); p.setAttribute("d", d); svg.appendChild(p); }
    return svg;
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
    for (const [v, lbl] of [["default", "原廠鈴聲"], ["youtube", "自選 YouTube"], ["tts", "合成語音提醒"]]) sel.appendChild(new Option(lbl, v));
    sel.value = val === "youtube" || val === "tts" ? val : "default";
    return sel;
  }

  function extractYoutubeVideoId(raw) {
    const s = String(raw || "").trim();
    if (!s) return "";
    if (/^[A-Za-z0-9_-]{11}$/.test(s)) return s;
    const m = s.match(/(?:[?&]v=|youtu\.be\/|youtube\.com\/(?:shorts|embed|live)\/)([A-Za-z0-9_-]{11})(?:[?&#/]|$)/i);
    return m ? m[1] : "";
  }

  globalThis.initBoxAlarms = function initBoxAlarms(ctx) {
    const { alarmsPanel, statusEl, apiJson, setBanner, runBusy, mapMqttErr, formatPushNote, onReload } = ctx;
    const askConfirm = (ctx && ctx.confirmModal) || (globalThis.BaoPortalCommon && globalThis.BaoPortalCommon.confirmModal);
    let currentDevid = "";
    let activePreview = null;
    let activeBrowserPreview = null;
    let previewSeq = 0;
    let browserAudioEl = null;
    let browserPreviewBar = null;
    let browserPreviewTitle = null;

    const formatPreviewError = (err, fallback) => {
      const msg = String((err && err.message) || ""), code = String((err && err.code) || "");
      return (code.startsWith("YT_") || code.startsWith("TTS_") || code.startsWith("QUOTA_") || code === "PORTAL_INVALID_INPUT" || (err && err.status === 502 && msg))
        ? (msg || fallback) : mapMqttErr(err, fallback);
    };
    const nagUi = () => globalThis.BaoAlarmNagUi || null;
    const mkModeCell = (opts) => {
      const u = nagUi();
      if (u && typeof u.buildModeCell === "function") return u.buildModeCell(opts);
      const td = el("td", "col-mode");
      return { td, readValues: () => ({}), applyValues: () => {} };
    };

    const _ICONS = {
      stop: ["M6 6h12v12H6z"],
      browser: ["M3 18v-6a9 9 0 0 1 18 0v6", "M21 19a2 2 0 0 1-2 2h-1v-6h3z", "M3 19a2 2 0 0 0 2 2h1v-6H3z"],
      speaker: ["M4.9 19.1C1 15.2 1 8.8 4.9 4.9", "M7.8 16.2c-2.3-2.3-2.3-6.1 0-8.5", "M16.2 7.8c2.3 2.3 2.3 6.1 0 8.5", "M19.1 4.9C23 8.8 23 15.2 19.1 19.1", "M12 12a1 1 0 1 0 0-.01z"],
    };

    function setPreviewTargetUi(btn, target, isPlaying, rtype = "youtube") {
      const active = Boolean(isPlaying);
      const isBrw = target === "browser";
      btn.replaceChildren();
      btn.appendChild(svgIcon(active ? _ICONS.stop : (isBrw ? _ICONS.browser : _ICONS.speaker), 15, true));
      btn.appendChild(el("span", null, active ? (isBrw ? "停聽" : "停播") : (isBrw ? "網頁" : "機臺")));
      const roleCls = isBrw ? "alarm-preview-browser-btn" : "alarm-preview-speaker-btn";
      btn.className = active
        ? `btn btn-sm btn-danger alarm-yt-preview-btn ${roleCls} is-playing`
        : `btn btn-sm alarm-yt-preview-btn ${roleCls}`;
      btn.setAttribute("data-preview-target", isBrw ? "browser" : "speaker");
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      if (isBrw) {
        btn.setAttribute("aria-label", active ? "停止網頁播放" : "網頁播放");
        btn.title = rtype === "default"
          ? "原廠內建鈴聲僅支援機臺播放"
          : (active ? "停止在瀏覽器試聽" : "在目前瀏覽器試聽（不會傳送到小豹音箱）");
      } else {
        btn.setAttribute("aria-label", active ? "停止機臺播放" : "機臺播放");
        btn.title = active ? "點擊停止小豹音箱預聽" : "傳送到小豹音箱試聽鬧鐘音訊或語音提醒";
      }
    }

    function stopBrowserPreview({ notify = false, onlyBodyRow = false } = {}) {
      if (activeBrowserPreview && onlyBodyRow && activeBrowserPreview.isAddRow) return;
      const prev = activeBrowserPreview;
      activeBrowserPreview = null;
      setVisible(browserPreviewBar, false);
      if (browserAudioEl) {
        if (typeof browserAudioEl.pause === "function") browserAudioEl.pause();
        if (typeof browserAudioEl.removeAttribute === "function") browserAudioEl.removeAttribute("src");
        else browserAudioEl.src = "";
      }
      if (prev) {
        prev.setIdle();
        if (notify) {
          if (prev.onState) prev.onState("saved", "");
          setBanner(statusEl, "已停止網頁試聽。");
        }
      }
    }

    async function sendPauseSilent(devid) {
      if (!devid) return null;
      const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/mqtt/control`, { method: "POST", body: JSON.stringify({ command: "pause" }) });
      const pb = (res && res.playback) || (res && res.delivery && res.delivery.playback) || null;
      const bootId = (res && res.server_boot_id) || (res && res.delivery && res.delivery.server_boot_id) || "";
      if (pb) {
        if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof globalThis.CustomEvent === "function") {
          window.dispatchEvent(new globalThis.CustomEvent("bao:playback-updated", { detail: { devid, playback: pb, server_boot_id: bootId } }));
        } else if (globalThis.BaoGlobalDock && typeof globalThis.BaoGlobalDock.renderSnapshot === "function") {
          globalThis.BaoGlobalDock.renderSnapshot(pb, bootId);
        }
      }
      return res;
    }
    function clearActivePreviewLocal({ onlyBodyRow = false } = {}) {
      if (!activePreview || (onlyBodyRow && activePreview.isAddRow)) return;
      const prev = activePreview; activePreview = null; previewSeq += 1; prev.aborted = true; prev.setIdle();
    }
    async function stopActivePreview({ sendPause = true, notify = true, targetDevid = currentDevid } = {}) {
      if (!activePreview) return;
      const prev = activePreview; activePreview = null; previewSeq += 1; prev.aborted = true; prev.setIdle();
      if (sendPause && targetDevid && prev.started) {
        try {
          await sendPauseSilent(targetDevid);
          if (prev.onState) prev.onState("saved", "已停播");
          if (notify) setBanner(statusEl, "已送出停止預聽指令至小豹。");
        } catch (err) {
          if (prev.onState) prev.onState("err", "⚠ 失敗");
          if (notify) setBanner(statusEl, mapMqttErr(err, "停止預聽失敗"), true);
        }
      } else if (notify) {
        if (prev.onState) prev.onState("saved", "已停播");
        setBanner(statusEl, "已取消預聽。");
      }
    }

    function buildYtCellGroup(ytInp, getRtypeFn, getTitleFn, onState, { isAddRow = false, alarmId = "" } = {}) {
      const rowWrap = el("div", "alarm-yt-cell-wrap");
      const browserBtn = Object.assign(el("button", "btn btn-sm alarm-yt-preview-btn alarm-preview-browser-btn"), { type: "button" });
      const speakerBtn = Object.assign(el("button", "btn btn-sm alarm-yt-preview-btn alarm-preview-speaker-btn"), { type: "button" });
      setPreviewTargetUi(browserBtn, "browser", false);
      setPreviewTargetUi(speakerBtn, "speaker", false);
      rowWrap.appendChild(ytInp); rowWrap.appendChild(browserBtn); rowWrap.appendChild(speakerBtn);

      const resetSelf = (statusKind, statusLabel) => {
        if (activePreview && activePreview.btn === speakerBtn) { activePreview.aborted = true; activePreview = null; previewSeq += 1; }
        if (activeBrowserPreview && activeBrowserPreview.btn === browserBtn) stopBrowserPreview({ notify: false });
        const rt = typeof getRtypeFn === "function" ? getRtypeFn() : "youtube";
        setPreviewTargetUi(browserBtn, "browser", false, rt);
        setPreviewTargetUi(speakerBtn, "speaker", false, rt);
        if (statusKind && onState) onState(statusKind, statusLabel || "");
      };

      const syncBtns = (isCustom) => {
        const rt = typeof getRtypeFn === "function" ? getRtypeFn() : "default";
        if (!isCustom) {
          setPreviewTargetUi(browserBtn, "browser", false, "default");
          setPreviewTargetUi(speakerBtn, "speaker", false, "default");
        }
        browserBtn.disabled = !isCustom || rt === "default";
        speakerBtn.disabled = !isCustom;
        setVisible(browserBtn, isCustom);
        setVisible(speakerBtn, isCustom);
        if (!isCustom && activePreview && activePreview.btn === speakerBtn) stopActivePreview({ sendPause: true, notify: false });
        if (!isCustom && activeBrowserPreview && activeBrowserPreview.btn === browserBtn) stopBrowserPreview({ notify: false });
      };

      speakerBtn.addEventListener("ended", () => resetSelf("saved", ""));
      speakerBtn.addEventListener("error", () => resetSelf("err", "⚠ 失敗"));

      browserBtn.addEventListener("click", () => {
        if (activeBrowserPreview && activeBrowserPreview.btn === browserBtn) {
          stopBrowserPreview({ notify: true });
          return;
        }
        const rawRt = typeof getRtypeFn === "function" ? getRtypeFn() : "default";
        const rtype = rawRt === "tts" ? "tts" : (rawRt === "youtube" ? "youtube" : "default");
        if (rtype === "default") {
          setBanner(statusEl, "原廠內建鈴聲僅支援機臺播放。", true);
          return;
        }
        const src = String(ytInp.value || "").trim();
        let audioUrl = "";
        let label = "";
        if (rtype === "youtube") {
          const vid = extractYoutubeVideoId(src);
          if (!vid) {
            if (onState) onState("pending", "待貼連結");
            setBanner(statusEl, "請先貼上有效的 YouTube 連結或 11 碼影片 ID 再網頁試聽。", true);
            return;
          }
          audioUrl = `/api/portal/media/preview/${encodeURIComponent(vid)}.m4a`;
          label = (typeof getTitleFn === "function" && getTitleFn()) || vid;
        } else {
          if (!src) {
            if (onState) onState("pending", "待輸內容");
            setBanner(statusEl, "請先輸入定時廣播內容（1–200 字）再網頁試聽。", true);
            return;
          }
          if (!currentDevid) return;
          const qs = new URLSearchParams({ text: src });
          if (alarmId) qs.set("alarm_id", alarmId);
          audioUrl = `/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms/browser-tts-preview?${qs.toString()}`;
          label = src.slice(0, 32);
        }
        stopBrowserPreview({ notify: false });
        activeBrowserPreview = {
          btn: browserBtn,
          isAddRow,
          onState,
          setIdle: () => setPreviewTargetUi(browserBtn, "browser", false, rtype),
        };
        setPreviewTargetUi(browserBtn, "browser", true, rtype);
        if (browserPreviewTitle) browserPreviewTitle.textContent = `網頁試聽：${label}`;
        setVisible(browserPreviewBar, true);
        if (browserAudioEl) {
          browserAudioEl.src = audioUrl;
          if (typeof browserAudioEl.load === "function") browserAudioEl.load();
          if (typeof browserAudioEl.play === "function") browserAudioEl.play().catch(() => {});
        }
        if (onState) onState("saved", "網頁試聽中");
        setBanner(statusEl, `正在網頁試聽（${label}，僅目前瀏覽器播放）。`);
      });

      speakerBtn.addEventListener("click", async () => {
        if (!currentDevid) return;
        if (activePreview && activePreview.btn === speakerBtn) {
          await runBusy(speakerBtn, null, () => stopActivePreview({ sendPause: true, notify: true }));
          return;
        }
        const rtype = (typeof getRtypeFn === "function" ? getRtypeFn() : "youtube") === "tts" ? "tts" : "youtube";
        const src = String(ytInp.value || "").trim();
        if (!src) {
          if (onState) onState("pending", rtype === "tts" ? "待輸內容" : "待貼連結");
          setBanner(statusEl, rtype === "tts" ? "請先輸入定時廣播內容（1–200 字）再預聽。" : "請先貼上 YouTube 連結或 11 碼影片 ID 再預聽。", true);
          return;
        }
        if (activePreview) { const prev = activePreview; activePreview = null; prev.aborted = true; prev.setIdle(); }
        const devidAtStart = currentDevid, mySeq = ++previewSeq;
        const entry = { seq: mySeq, btn: speakerBtn, isAddRow, aborted: false, started: false, onState, setIdle: () => setPreviewTargetUi(speakerBtn, "speaker", false, rtype) };
        activePreview = entry; setPreviewTargetUi(speakerBtn, "speaker", true, rtype);
        if (onState) onState("saving", rtype === "tts" ? "合成中…" : "送出中…");
        try {
          const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devidAtStart)}/alarms/preview-ringtone`, {
            method: "POST",
            body: JSON.stringify({ ringtone_type: rtype, ringtone_source: src, ringtone_title: typeof getTitleFn === "function" ? getTitleFn() : "" }),
          });
          if (entry.aborted || mySeq !== previewSeq || currentDevid !== devidAtStart) {
            if (!activePreview) await sendPauseSilent(devidAtStart).catch(() => {});
            return;
          }
          entry.started = true;
          if (onState) onState("saved", "機臺播放中");
          setBanner(statusEl, `已傳送預聽至小豹（${(res && (res.video_id || res.ringtone_title)) || src.slice(0, 24)}）`);
        } catch (err) {
          if (entry.aborted || mySeq !== previewSeq) return;
          activePreview = null; setPreviewTargetUi(speakerBtn, "speaker", false, rtype);
          if (onState) onState("err", "⚠ 失敗");
          setBanner(statusEl, formatPreviewError(err, rtype === "tts" ? "無法合成或播放語音預聽" : "無法傳送 YouTube 預聽至小豹"), true);
        }
      });

      return { rowWrap, syncBtns, resetSelf, toggleBtn: speakerBtn, speakerBtn, browserBtn };
    }

    function buildAlarmSheetRow(al) {
      const tr = el("tr", "alarm-row");
      tr.setAttribute("data-alarm-id", String(al.alarm_id || ""));
      const parts = String(al.time_hhmm || "07:30").split(":");
      const normType = (v) => (v === "youtube" || v === "tts" ? v : "default");
      const normNag = (src) => (nagUi() ? nagUi().normalizeNagFields(src) : {});
      const saved = {
        enabled: Boolean(al.enabled), hh: pad2(parts[0] || "07"), mm: pad2(parts[1] || "30"),
        repeat_mask: String(al.repeat_mask || ""), label: String(al.label || ""),
        ringtone_type: normType(al.ringtone_type),
        ringtone_source: String(al.ringtone_source || al.ringtone_video_id || ""),
        ringtone_title: String(al.ringtone_title || ""),
        cached_offline: Boolean(al.cached_offline),
        ...normNag(al),
      };

      const tdEn = el("td", "col-en"), cbEn = mkCtrl("input", "alarm-cell-check", `啟用 ${saved.hh}:${saved.mm} 鬧鐘`, "", "", { type: "checkbox", checked: saved.enabled });
      tdEn.appendChild(cbEn);
      const { tdTime, hourSel, minSel } = buildTimeCell(saved.hh, saved.mm, "", "", "", "鬧鐘小時", "鬧鐘分鐘");
      const repLbl = (REPEAT_PRESETS.find((r) => r[0] === saved.repeat_mask) || [])[1] || saved.repeat_mask || "單次";
      tdTime.appendChild(el("div", "mobile-fold-sub muted", `${repLbl} · ${saved.alarm_mode === "nag" ? "催促" : "一般"}`));
      const tdRep = el("td", "col-rep"), repSel = buildRepeatSelect("重複週期", saved.repeat_mask, "", "");
      tdRep.appendChild(repSel);
      const modeCell = mkModeCell({ initial: saved, onCommit: (vals) => patchRow(vals, () => modeCell.applyValues(saved)) });
      const tdRtype = el("td", "col-rtype"), rtypeSel = buildRingtoneSelect("", "", "鬧鈴型態", saved.ringtone_type);
      tdRtype.appendChild(rtypeSel);
      const tdYt = el("td", "col-yt"), ytInp = mkCtrl("input", "alarm-cell-input alarm-cell-yt", "鈴聲或定時廣播內容", "", "", { type: "text" });
      const ytSub = Object.assign(el("div", "alarm-yt-sub hidden"), { hidden: true });
      const cachedBadge = Object.assign(el("span", "badge badge-ok alarm-cached-badge hidden", "✓ 離線"), { hidden: true, title: "已快取至本機／共用媒體庫，可離線快速響鈴" });
      const cellStatus = Object.assign(el("span", "alarm-cell-status is-saved hidden", ""), { hidden: true });
      cellStatus.setAttribute("aria-live", "polite");

      const setRowState = (kind, labelText) => {
        tr.classList.remove("is-err", "is-pending");
        if (kind === "err") tr.classList.add("is-err");
        else if (kind === "pending") tr.classList.add("is-pending");
        const txt = kind === "saved" ? "" : String(labelText || "");
        cellStatus.className = "alarm-cell-status" + (kind ? ` is-${kind}` : "");
        cellStatus.textContent = txt;
        setVisible(cellStatus, Boolean(txt));
      };
      const ytGroup = buildYtCellGroup(ytInp, () => rtypeSel.value, () => (rtypeSel.value === "youtube" ? saved.ringtone_title : ""), setRowState, { isAddRow: false, alarmId: String(al.alarm_id || "") });
      tdYt.appendChild(ytGroup.rowWrap); tdYt.appendChild(ytSub); tdYt.appendChild(cachedBadge);
      const tdAct = el("td", "col-act"), actWrap = el("div", "alarm-cell-actions");
      const delBtn = Object.assign(el("button", "btn btn-danger btn-sm alarm-del-btn"), { type: "button" });
      delBtn.setAttribute("aria-label", "刪除鬧鐘"); delBtn.setAttribute("data-tooltip", "刪除鬧鐘");
      delBtn.appendChild(svgIcon(["M3 6h18", "M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2", "M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6", "M10 11v6", "M14 11v6"], 16, true));
      actWrap.appendChild(cellStatus); actWrap.appendChild(delBtn); tdAct.appendChild(actWrap);
      for (const td of [tdEn, tdTime, tdRep, modeCell.td, tdRtype, tdYt, tdAct]) tr.appendChild(td);

      const syncYtSub = (text, isHint) => {
        ytSub.textContent = text || ""; setVisible(ytSub, Boolean(text));
        if (text && !isHint) ytInp.title = text; else ytInp.removeAttribute("title");
      };
      const applyRingtoneUi = (rtype, sourceVal, titleVal, cachedFlag = saved.cached_offline) => {
        const isCustom = rtype === "youtube" || rtype === "tts", isTts = rtype === "tts";
        ytGroup.syncBtns(isCustom); ytInp.disabled = !isCustom; ytInp.maxLength = isTts ? 200 : 512;
        ytInp.placeholder = isTts ? "輸入定時廣播內容（1–200字）" : (isCustom ? "貼上連結或 11 碼 ID" : "原廠預設");
        ytInp.value = isCustom ? (sourceVal || "") : "";
        syncYtSub(rtype === "youtube" ? (titleVal || "") : "", false);
        setVisible(cachedBadge, isCustom && Boolean(cachedFlag));
      };
      applyRingtoneUi(saved.ringtone_type, saved.ringtone_source, saved.ringtone_title, saved.cached_offline);

      let reqSeq = 0, committingYtKey = "";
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
              ringtone_type: normType(updated.ringtone_type),
              ringtone_source: String(updated.ringtone_source || updated.ringtone_video_id || ""),
              ringtone_title: String(updated.ringtone_title || ""),
              cached_offline: Boolean(updated.cached_offline),
              ...normNag(updated),
            });
            if (curReq === reqSeq) modeCell.applyValues(saved);
            const srcSent = Object.prototype.hasOwnProperty.call(fields, "ringtone_source");
            if (document.activeElement !== ytInp || (srcSent && ytInp.value.trim() === String(fields.ringtone_source || "").trim())) {
              applyRingtoneUi(saved.ringtone_type, saved.ringtone_source, saved.ringtone_title, saved.cached_offline);
            } else if (saved.ringtone_type === "youtube" && saved.ringtone_title) syncYtSub(saved.ringtone_title, false);
          }
          if (curReq === reqSeq) setRowState("saved", "");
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

      async function commitYtUrl() {
        const rtype = rtypeSel.value;
        if (rtype !== "youtube" && rtype !== "tts") return;
        const nextSrc = String(ytInp.value || "").trim();
        if (!nextSrc) { setRowState("pending", rtype === "tts" ? "待輸內容" : "待貼連結"); syncYtSub("按 Enter 或離開欄位儲存", true); return; }
        const key = `${rtype}|${nextSrc}`;
        if ((saved.ringtone_type === rtype && nextSrc === saved.ringtone_source) || committingYtKey === key) { setRowState("saved", ""); return; }
        committingYtKey = key;
        try { if (await patchRow({ ringtone_type: rtype, ringtone_source: nextSrc })) syncYtSub(saved.ringtone_type === "youtube" ? (saved.ringtone_title || "") : "", false); }
        finally { if (committingYtKey === key) committingYtKey = ""; }
      }

      rtypeSel.addEventListener("change", () => {
        const nextType = normType(rtypeSel.value);
        if (nextType === "default") {
          committingYtKey = ""; applyRingtoneUi("default", "", "");
          if (saved.ringtone_type === "default") { setRowState("saved", ""); return undefined; }
          return patchRow({ ringtone_type: "default", ringtone_source: "", ringtone_title: "" }, () => {
            rtypeSel.value = saved.ringtone_type; applyRingtoneUi(saved.ringtone_type, saved.ringtone_source, saved.ringtone_title);
          });
        }
        const switchedOther = saved.ringtone_type !== nextType && ytInp.value.trim() === saved.ringtone_source;
        if (switchedOther) ytInp.value = "";
        ytGroup.syncBtns(true); ytInp.disabled = false; ytInp.maxLength = nextType === "tts" ? 200 : 512;
        ytInp.placeholder = nextType === "tts" ? "輸入定時廣播內容（1–200字）" : "貼上連結或 11 碼 ID";
        if (!String(ytInp.value || "").trim()) {
          setRowState("pending", nextType === "tts" ? "待輸內容" : "待貼連結"); syncYtSub("按 Enter 或離開欄位儲存", true);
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
          setRowState("saved", ""); if (typeof ytInp.blur === "function") ytInp.blur();
        }
        return undefined;
      });
      delBtn.addEventListener("click", async () => {
        if (typeof askConfirm === "function") {
          const ok = await askConfirm("刪除鬧鐘", `確定要刪除 ${saved.hh}:${saved.mm} 鬧鐘嗎？此動作無法復原。`);
          if (!ok) return;
        }
        return runBusy(delBtn, null, async () => {
          try {
            if (activePreview && activePreview.btn === ytGroup.speakerBtn) await stopActivePreview({ sendPause: true, notify: false });
            if (activeBrowserPreview && activeBrowserPreview.btn === ytGroup.browserBtn) stopBrowserPreview({ notify: false });
            const res = await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms/${encodeURIComponent(al.alarm_id)}`, { method: "DELETE" });
            setBanner(statusEl, "已刪除鬧鐘" + formatPushNote(res));
            if (typeof onReload === "function") await onReload(currentDevid);
          } catch (err) { setBanner(statusEl, err.message || "刪除鬧鐘失敗", true); }
        });
      });
      return tr;
    }

    function buildAlarmScaffold() {
      alarmsPanel.replaceChildren();
      alarmsPanel.appendChild(el("h3", null, "本機鬧鐘"));
      alarmsPanel.appendChild(el("p", "muted alarm-sheet-hint", "直接在表格內修改時間、重複、模式或鬧鈴內容即可原地儲存。"));
      const nagBanner = Object.assign(el("div", "alarm-nag-banner hidden"), { id: "alarm-active-nag-banner", hidden: true });
      browserPreviewBar = Object.assign(el("div", "alarm-browser-preview hidden"), { id: "alarm-browser-preview-bar", hidden: true });
      browserPreviewTitle = el("span", "alarm-browser-preview-title", "");
      browserAudioEl = Object.assign(el("audio"), { id: "alarm-browser-preview-audio", controls: true, preload: "none" });
      const stopBrwBtn = Object.assign(el("button", "btn btn-sm", "停止試聽"), { id: "alarm-browser-preview-stop", type: "button" });
      stopBrwBtn.addEventListener("click", () => stopBrowserPreview({ notify: true }));
      browserAudioEl.addEventListener("ended", () => stopBrowserPreview({ notify: false }));
      browserAudioEl.addEventListener("error", () => {
        if (!activeBrowserPreview) return;
        const prev = activeBrowserPreview;
        stopBrowserPreview({ notify: false });
        if (prev.onState) prev.onState("err", "⚠ 失敗");
        setBanner(statusEl, "網頁試聽音訊載入失敗。", true);
      });
      browserPreviewBar.appendChild(browserPreviewTitle);
      browserPreviewBar.appendChild(browserAudioEl);
      browserPreviewBar.appendChild(stopBrwBtn);
      const form = Object.assign(el("form", "alarm-create-form"), { id: "alarm-create-form" });
      const wrap = Object.assign(el("div", "alarm-sheet-wrap section-gap-sm"), { id: "box-alarms-list" });
      const table = el("table", "alarm-sheet"), thead = document.createElement("thead"), hdrRow = document.createElement("tr");
      for (const [cls, txt] of [["col-en", "啟用"], ["col-time", "時間"], ["col-rep", "重複"], ["col-mode", "模式"], ["col-rtype", "鬧鈴型態"], ["col-yt", "鈴聲 / 廣播內容"], ["col-act", "操作"]]) {
        hdrRow.appendChild(el("th", cls, txt));
      }
      thead.appendChild(hdrRow);
      const tbody = Object.assign(document.createElement("tbody"), { id: "box-alarms-tbody" });
      const tfoot = document.createElement("tfoot"), addRow = el("tr", "alarm-add-row");
      const tdAddEn = el("td", "col-en"); tdAddEn.appendChild(Object.assign(el("span", "alarm-add-marker", "＋"), { title: "新增一列鬧鐘" }));
      const { tdTime: tdAddTime, hourSel, minSel } = buildTimeCell("07", "30", "alarm-hour", "alarm-min", "alarm-create-form", "新增鬧鐘小時", "新增鬧鐘分鐘");
      const tdAddRep = el("td", "col-rep"), repSel = buildRepeatSelect("新增重複週期", "", "alarm-repeat", "alarm-create-form");
      tdAddRep.appendChild(repSel);
      const addModeCell = mkModeCell({ initial: {}, formId: "alarm-create-form", modeId: "alarm-mode", intId: "alarm-nag-interval", maxId: "alarm-nag-max", dndId: "alarm-override-dnd" });
      const tdAddRtype = el("td", "col-rtype"), ringtoneSel = buildRingtoneSelect("alarm-ringtone-type", "alarm-create-form", "新增鬧鈴型態", "default");
      tdAddRtype.appendChild(ringtoneSel);
      const tdAddYt = el("td", "col-yt"), ytUrlInp = mkCtrl("input", "alarm-cell-input alarm-cell-yt", "新增鈴聲或定時廣播內容", "alarm-yt-url", "alarm-create-form", { type: "text", placeholder: "原廠預設", disabled: true });
      const addYtGroup = buildYtCellGroup(ytUrlInp, () => ringtoneSel.value, () => "", null, { isAddRow: true });
      tdAddYt.appendChild(addYtGroup.rowWrap);
      const tdAddAct = el("td", "col-act"), addActs = el("div", "alarm-cell-actions");
      const addBtn = Object.assign(el("button", "btn btn-sm btn-primary", "+ 新增"), { id: "alarm-submit-btn", type: "submit" });
      addBtn.setAttribute("form", "alarm-create-form"); addActs.appendChild(addBtn); tdAddAct.appendChild(addActs);
      for (const td of [tdAddEn, tdAddTime, tdAddRep, addModeCell.td, tdAddRtype, tdAddYt, tdAddAct]) addRow.appendChild(td);
      tfoot.appendChild(addRow); table.appendChild(thead); table.appendChild(tbody); table.appendChild(tfoot);
      wrap.appendChild(table); alarmsPanel.appendChild(nagBanner); alarmsPanel.appendChild(browserPreviewBar); alarmsPanel.appendChild(form); alarmsPanel.appendChild(wrap);

      const syncAddRingtone = () => {
        const rt = ringtoneSel.value, isCustom = rt === "youtube" || rt === "tts", isTts = rt === "tts";
        addYtGroup.syncBtns(isCustom); ytUrlInp.disabled = !isCustom; ytUrlInp.required = isCustom;
        ytUrlInp.maxLength = isTts ? 200 : 512;
        ytUrlInp.placeholder = isTts ? "輸入定時廣播內容（1–200字）" : (isCustom ? "貼上連結或 11 碼 ID" : "原廠預設");
        if (!isCustom) ytUrlInp.value = "";
      };
      ringtoneSel.addEventListener("change", () => syncAddRingtone());
      syncAddRingtone();

      let creating = false;
      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        if (!currentDevid || creating) return;
        const timeHhmm = `${pad2(hourSel.value)}:${pad2(minSel.value)}`, rtVal = ringtoneSel.value;
        const rtype = rtVal === "youtube" || rtVal === "tts" ? rtVal : "default", ytSource = String(ytUrlInp.value || "").trim();
        if (rtype !== "default" && !ytSource) {
          setBanner(statusEl, rtype === "tts" ? "選擇合成語音提醒時請輸入定時廣播內容（1–200 字）。" : "選擇 YouTube 鈴聲時請貼上 YouTube 影片網址或 11 碼影片 ID。", true);
          return;
        }
        creating = true;
        try {
          await runBusy(addBtn, "新增中…", async () => {
            try {
              const res = await apiJson(`/api/portal/devices/${encodeURIComponent(currentDevid)}/alarms`, {
                method: "POST", body: JSON.stringify({ time_hhmm: timeHhmm, repeat_mask: repSel.value, label: "", enabled: true, ringtone_type: rtype, ringtone_source: rtype !== "default" ? ytSource : "", ringtone_title: "", ...addModeCell.readValues() }),
              });
              repSel.value = ""; ringtoneSel.value = "default"; addModeCell.applyValues({}); syncAddRingtone();
              setBanner(statusEl, `已新增鬧鐘（${timeHhmm}）` + formatPushNote(res));
              if (typeof onReload === "function") await onReload(currentDevid);
            } catch (err) { setBanner(statusEl, err.message || "新增鬧鐘失敗", true); }
          });
        } finally { creating = false; }
      });
    }

    buildAlarmScaffold();
    const resolveFallbackDevid = () => {
      const dock = globalThis.BaoGlobalDock || globalThis.BaoStickyPlayer;
      if (dock && typeof dock.getActiveDevid === "function") {
        const d = dock.getActiveDevid();
        if (d) return d;
      }
      const dockSel = document.getElementById("dock-dev-select");
      return (dockSel && dockSel.value) || "";
    };
    const setDevid = (devid) => {
      const next = devid || "";
      if (next !== currentDevid) {
        clearActivePreviewLocal({ onlyBodyRow: false });
        stopBrowserPreview({ notify: false, onlyBodyRow: false });
      }
      currentDevid = next;
    };
    if (!currentDevid) currentDevid = resolveFallbackDevid();
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("bao:device-changed", (ev) => {
        const d = (ev && ev.detail && ev.detail.devid) || resolveFallbackDevid();
        if (d) setDevid(d);
      });
    }
    return {
      setDevid,
      renderAlarms(alarms, activeNags = []) {
        const u = nagUi();
        if (u && typeof u.renderActiveNagBanner === "function") {
          u.renderActiveNagBanner({ container: document.getElementById("alarm-active-nag-banner"), devid: currentDevid, activeNags, statusEl, apiJson, setBanner, runBusy, onAcked: onReload });
        }
        const tbody = document.getElementById("box-alarms-tbody");
        if (!tbody) return;
        clearActivePreviewLocal({ onlyBodyRow: true });
        stopBrowserPreview({ notify: false, onlyBodyRow: true });
        tbody.replaceChildren();
        const items = Array.isArray(alarms) ? alarms : [];
        if (!items.length) {
          const emptyTr = el("tr", "alarm-empty-row"), emptyTd = el("td", "muted", "尚未設定鬧鐘，請在新增列輸入時間後按「+ 新增」。");
          emptyTd.colSpan = 7; emptyTd.setAttribute("colspan", "7"); emptyTr.appendChild(emptyTd); tbody.appendChild(emptyTr);
          return;
        }
        for (const al of items) tbody.appendChild(buildAlarmSheetRow(al));
      },
    };
  };
})();
