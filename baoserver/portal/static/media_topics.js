/* Excel-like personal media topics sheet & inline editor extracted from media_prefs.js (A63). */
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function mkCellInput(node, { id, type = "text", cls = "alarm-cell-input", ariaLabel = "", placeholder = "", maxLen = 0, min = "", max = "", defVal = null, defChecked = null, required = false, formId = "" } = {}) {
    const inp = node || document.createElement("input");
    inp.type = type;
    inp.className = cls;
    if (id) inp.id = id;
    if (ariaLabel) inp.setAttribute("aria-label", ariaLabel);
    if (placeholder) inp.placeholder = placeholder;
    if (maxLen) inp.maxLength = maxLen;
    if (min !== "") inp.min = String(min);
    if (max !== "") inp.max = String(max);
    if (required) inp.required = true;
    if (formId) inp.setAttribute("form", formId);
    if (defVal !== null && (inp.value === "" || inp.value === undefined)) inp.value = String(defVal);
    if (defChecked !== null && inp.checked === undefined) inp.checked = Boolean(defChecked);
    return inp;
  }

  function parseDurationCell(rawVal) {
    const s = String(rawVal ?? "").trim();
    if (!/^\d+$/.test(s)) return null;
    const n = Number(s);
    return Number.isSafeInteger(n) && n >= 0 && n <= 86400 ? n : null;
  }

  function bindExcelCell(inp, commitFn, revertFn) {
    inp.addEventListener("change", commitFn);
    inp.addEventListener("blur", commitFn);
    inp.addEventListener("keydown", async (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        if (await commitFn() && typeof inp.blur === "function") inp.blur();
      } else if (ev.key === "Escape") {
        revertFn();
        if (typeof inp.blur === "function") inp.blur();
      }
    });
  }

  globalThis.initMediaTopics = function initMediaTopics(ctx) {
    const { statusEl, apiJson, setBanner, withButtonBusy, onReload } = ctx;
    const tpForm = document.getElementById("media-topic-form");
    let tpName = document.getElementById("mt-name");
    let tpQuery = document.getElementById("mt-query");
    let tpMinDur = document.getElementById("mt-min-dur");
    let tpMaxDur = document.getElementById("mt-max-dur");
    let tpSkipLive = document.getElementById("mt-skip-live");
    let tpPinned = document.getElementById("mt-pinned");
    let tpAddBtn = document.getElementById("mt-add-btn");
    const tpList = document.getElementById("media-topics-list");
    let tpTbody = document.getElementById("media-topics-tbody");

    function ensureTopicSheet() {
      if (tpTbody || !tpList) return;
      tpList.className = "alarm-sheet-wrap excel-sheet-wrap section-gap-sm";
      const table = el("table", "alarm-sheet excel-sheet topic-sheet");
      const thead = document.createElement("thead");
      const hdr = document.createElement("tr");
      for (const [cls, txt] of [["col-pin", "常用"], ["col-tname", "主題名稱"], ["col-tquery", "搜尋關鍵字"], ["col-tdur", "最短(秒)"], ["col-tdur", "最長(秒)"], ["col-skip", "略過直播"], ["col-act", "操作"]]) {
        hdr.appendChild(el("th", cls, txt));
      }
      thead.appendChild(hdr);
      tpTbody = Object.assign(document.createElement("tbody"), { id: "media-topics-tbody" });

      const tfoot = document.createElement("tfoot");
      const addRow = el("tr", "alarm-add-row");
      const fId = "media-topic-form";
      tpPinned = mkCellInput(tpPinned, { id: "mt-pinned", type: "checkbox", cls: "alarm-cell-check", ariaLabel: "設為常用主題", formId: fId });
      tpName = mkCellInput(tpName, { id: "mt-name", ariaLabel: "新增主題名稱", placeholder: "主題名稱（例：財經新聞）", maxLen: 60, required: true, formId: fId });
      tpQuery = mkCellInput(tpQuery, { id: "mt-query", ariaLabel: "新增搜尋關鍵字", placeholder: "搜尋關鍵字（例：台股 盤後）", maxLen: 120, required: true, formId: fId });
      tpMinDur = mkCellInput(tpMinDur, { id: "mt-min-dur", type: "number", cls: "alarm-cell-input alarm-cell-num", ariaLabel: "最短秒數", min: 0, max: 86400, defVal: "0", formId: fId });
      tpMaxDur = mkCellInput(tpMaxDur, { id: "mt-max-dur", type: "number", cls: "alarm-cell-input alarm-cell-num", ariaLabel: "最長秒數", min: 0, max: 86400, defVal: "0", formId: fId });
      tpSkipLive = mkCellInput(tpSkipLive, { id: "mt-skip-live", type: "checkbox", cls: "alarm-cell-check", ariaLabel: "略過直播影片", defChecked: true, formId: fId });

      const legacyBtn = tpForm && typeof tpForm.querySelector === "function" ? tpForm.querySelector('button[type="submit"]') : null;
      tpAddBtn = tpAddBtn || legacyBtn || el("button", "btn btn-primary btn-sm", "+ 新增");
      Object.assign(tpAddBtn, { id: "mt-add-btn", type: "submit", className: "btn btn-primary btn-sm", textContent: "+ 新增" });
      tpAddBtn.setAttribute("form", fId);
      const actWrap = el("div", "alarm-cell-actions");
      actWrap.appendChild(tpAddBtn);

      for (const [cls, child] of [["col-pin", tpPinned], ["col-tname", tpName], ["col-tquery", tpQuery], ["col-tdur", tpMinDur], ["col-tdur", tpMaxDur], ["col-skip", tpSkipLive], ["col-act", actWrap]]) {
        const td = el("td", cls);
        td.appendChild(child);
        addRow.appendChild(td);
      }
      tfoot.appendChild(addRow);
      table.appendChild(thead);
      table.appendChild(tpTbody);
      table.appendChild(tfoot);
      tpList.replaceChildren(table);
    }

    function buildTopicSheetRow(tp) {
      const tr = el("tr", "alarm-row topic-row");
      tr.setAttribute("data-topic-id", String(tp.id || ""));
      const saved = {
        pinned: Boolean(tp.pinned), topic_name: String(tp.topic_name || ""), query_text: String(tp.query_text || ""),
        min_duration_s: Number(tp.min_duration_s || 0), max_duration_s: Number(tp.max_duration_s || 0), skip_live: tp.skip_live !== false,
      };
      const cbPin = mkCellInput(null, { type: "checkbox", cls: "alarm-cell-check", ariaLabel: `設為常用主題：${saved.topic_name}` });
      cbPin.checked = saved.pinned;
      const nameInp = mkCellInput(null, { cls: "alarm-cell-input topic-cell-name", ariaLabel: "主題名稱", placeholder: "主題名稱", maxLen: 60 });
      nameInp.value = saved.topic_name;
      const queryInp = mkCellInput(null, { cls: "alarm-cell-input topic-cell-query", ariaLabel: "搜尋關鍵字", placeholder: "搜尋關鍵字", maxLen: 120 });
      queryInp.value = saved.query_text;
      const minInp = mkCellInput(null, { type: "number", cls: "alarm-cell-input alarm-cell-num topic-cell-min", ariaLabel: "最短秒數", placeholder: "0", min: 0, max: 86400 });
      minInp.value = String(saved.min_duration_s);
      const maxInp = mkCellInput(null, { type: "number", cls: "alarm-cell-input alarm-cell-num topic-cell-max", ariaLabel: "最長秒數", placeholder: "0", min: 0, max: 86400 });
      maxInp.value = String(saved.max_duration_s);
      const cbSkip = mkCellInput(null, { type: "checkbox", cls: "alarm-cell-check", ariaLabel: `略過直播：${saved.topic_name}` });
      cbSkip.checked = saved.skip_live;

      const actWrap = el("div", "alarm-cell-actions");
      const cellStatus = el("span", "alarm-cell-status is-saved", "✓ 已存");
      cellStatus.setAttribute("aria-live", "polite");
      const delBtn = Object.assign(el("button", "btn btn-sm btn-danger topic-del-btn", "刪除"), { type: "button" });
      actWrap.appendChild(cellStatus);
      actWrap.appendChild(delBtn);
      const foldHint = el("div", "mobile-fold-sub muted", `${saved.min_duration_s}–${saved.max_duration_s || "不限"}s · ${saved.skip_live ? "略過直播" : "含直播"}`);
      for (const [cls, child] of [["col-pin", cbPin], ["col-tname", nameInp], ["col-tquery", queryInp], ["col-tdur", minInp], ["col-tdur", maxInp], ["col-skip", cbSkip], ["col-act", actWrap]]) {
        const td = el("td", cls);
        td.appendChild(child);
        if (cls === "col-tname") td.appendChild(foldHint);
        tr.appendChild(td);
      }

      function setRowState(kind, labelText) {
        tr.classList.remove("is-err");
        if (kind === "err") tr.classList.add("is-err");
        cellStatus.className = "alarm-cell-status" + (kind ? ` is-${kind}` : "");
        cellStatus.textContent = labelText;
      }

      let reqSeq = 0, inflightKey = "";
      async function patchTopic(fields, rollbackFn) {
        const curReq = ++reqSeq;
        setRowState("saving", "儲存中…"); setBanner(statusEl, "");
        try {
          const res = await apiJson(`/api/portal/media/topics/${encodeURIComponent(tp.id)}`, { method: "PATCH", body: fields });
          const updated = (res && res.topic) || null;
          if (updated && curReq === reqSeq) {
            saved.pinned = Boolean(updated.pinned); saved.topic_name = String(updated.topic_name || saved.topic_name);
            saved.query_text = String(updated.query_text || saved.query_text);
            saved.min_duration_s = Number(updated.min_duration_s || 0); saved.max_duration_s = Number(updated.max_duration_s || 0);
            saved.skip_live = updated.skip_live !== false;
            cbPin.checked = saved.pinned; cbSkip.checked = saved.skip_live;
            if (document.activeElement !== nameInp) nameInp.value = saved.topic_name;
            if (document.activeElement !== queryInp) queryInp.value = saved.query_text;
            if (document.activeElement !== minInp) minInp.value = String(saved.min_duration_s);
            if (document.activeElement !== maxInp) maxInp.value = String(saved.max_duration_s);
            cbPin.setAttribute("aria-label", `設為常用主題：${saved.topic_name}`);
            cbSkip.setAttribute("aria-label", `略過直播：${saved.topic_name}`);
          }
          if (curReq === reqSeq) setRowState("saved", "✓ 已存");
          setBanner(statusEl, `已儲存主題「${saved.topic_name}」。`);
          return true;
        } catch (err) {
          if (typeof rollbackFn === "function") rollbackFn();
          setRowState("err", "⚠ 失敗");
          setBanner(statusEl, err.message || "更新主題失敗", true);
          return false;
        }
      }

      for (const [cb, key] of [[cbPin, "pinned"], [cbSkip, "skip_live"]]) {
        cb.addEventListener("change", () => {
          const prev = saved[key], next = Boolean(cb.checked);
          return next === prev ? undefined : patchTopic({ [key]: next }, () => { cb.checked = prev; });
        });
      }

      async function commitText(inp, fieldKey, emptyMsg) {
        const nextVal = String(inp.value || "").trim(), prevVal = saved[fieldKey];
        if (!nextVal) { inp.value = prevVal; setRowState("err", "⚠ 失敗"); setBanner(statusEl, emptyMsg, true); return false; }
        if (nextVal === prevVal) { inp.value = prevVal; setRowState("saved", "✓ 已存"); return true; }
        const opKey = `${fieldKey}:${nextVal}`;
        if (inflightKey === opKey) return false;
        inflightKey = opKey;
        try { return await patchTopic({ [fieldKey]: nextVal }, () => { inp.value = prevVal; }); }
        finally { if (inflightKey === opKey) inflightKey = ""; }
      }
      bindExcelCell(nameInp, () => commitText(nameInp, "topic_name", "主題名稱不可為空。"), () => { nameInp.value = saved.topic_name; setRowState("saved", "✓ 已存"); });
      bindExcelCell(queryInp, () => commitText(queryInp, "query_text", "搜尋關鍵字不可為空。"), () => { queryInp.value = saved.query_text; setRowState("saved", "✓ 已存"); });

      async function commitDurations() {
        const nextMin = parseDurationCell(minInp.value), nextMax = parseDurationCell(maxInp.value);
        if (nextMin === null || nextMax === null) { setRowState("err", "⚠ 失敗"); setBanner(statusEl, "秒數必須為 0 到 86400 之間的整數。", true); return false; }
        if (nextMax > 0 && nextMin > nextMax) { setRowState("err", "⚠ 失敗"); setBanner(statusEl, "最短秒數不可大於最長秒數（最長填 0 代表不限）。", true); return false; }
        if (nextMin === saved.min_duration_s && nextMax === saved.max_duration_s) {
          minInp.value = String(saved.min_duration_s); maxInp.value = String(saved.max_duration_s); setRowState("saved", "✓ 已存"); return true;
        }
        const opKey = `dur:${nextMin}:${nextMax}`;
        if (inflightKey === opKey) return false;
        inflightKey = opKey;
        const prevMin = saved.min_duration_s, prevMax = saved.max_duration_s, payload = {};
        if (nextMin !== prevMin) payload.min_duration_s = nextMin;
        if (nextMax !== prevMax) payload.max_duration_s = nextMax;
        try { return await patchTopic(payload, () => { minInp.value = String(prevMin); maxInp.value = String(prevMax); }); }
        finally { if (inflightKey === opKey) inflightKey = ""; }
      }
      const revertDur = () => { minInp.value = String(saved.min_duration_s); maxInp.value = String(saved.max_duration_s); setRowState("saved", "✓ 已存"); };
      bindExcelCell(minInp, commitDurations, revertDur);
      bindExcelCell(maxInp, commitDurations, revertDur);

      delBtn.addEventListener("click", () => withButtonBusy(delBtn, "刪除中…", async () => {
        try {
          await apiJson(`/api/portal/media/topics/${encodeURIComponent(tp.id)}`, { method: "DELETE" });
          setBanner(statusEl, `已刪除主題「${saved.topic_name}」。`);
          if (typeof onReload === "function") await onReload();
        } catch (err) {
          setBanner(statusEl, err.message || "刪除主題失敗", true);
        }
      }));
      return tr;
    }

    ensureTopicSheet();
    if (tpForm) {
      tpForm.addEventListener("submit", async (ev) => {
        ev.preventDefault(); setBanner(statusEl, "");
        const minD = parseDurationCell(tpMinDur ? tpMinDur.value : 0);
        const maxD = parseDurationCell(tpMaxDur ? tpMaxDur.value : 0);
        if (minD === null || maxD === null) { setBanner(statusEl, "秒數必須為 0 到 86400 之間的整數。", true); return; }
        if (maxD > 0 && minD > maxD) { setBanner(statusEl, "最短秒數不可大於最長秒數（最長填 0 代表不限）。", true); return; }
        const submitBtn = tpAddBtn || (typeof tpForm.querySelector === "function" ? tpForm.querySelector('button[type="submit"]') : null);
        await withButtonBusy(submitBtn, "儲存中…", async () => {
          try {
            await apiJson("/api/portal/media/topics", {
              method: "POST",
              body: { topic_name: (tpName.value || "").trim(), query_text: (tpQuery.value || "").trim(), min_duration_s: minD, max_duration_s: maxD, skip_live: !!(tpSkipLive && tpSkipLive.checked), pinned: !!(tpPinned && tpPinned.checked) },
            });
            tpName.value = ""; tpQuery.value = "";
            if (tpMinDur) tpMinDur.value = "0"; if (tpMaxDur) tpMaxDur.value = "0";
            if (tpSkipLive) tpSkipLive.checked = true; if (tpPinned) tpPinned.checked = false;
            setBanner(statusEl, "已新增主題預設。");
            if (typeof onReload === "function") await onReload();
          } catch (err) {
            setBanner(statusEl, err.message || "新增主題失敗", true);
          }
        });
      });
    }

    return {
      renderTopics(topics) {
        ensureTopicSheet();
        if (!tpTbody) return;
        tpTbody.replaceChildren();
        if (!topics.length) {
          const emptyRow = el("tr", "topic-empty-row");
          const td = el("td", "muted topic-empty-cell", "尚未建立喜好主題，可直接在新增列輸入並按「+ 新增」。");
          td.setAttribute("colspan", "7");
          emptyRow.appendChild(td);
          tpTbody.appendChild(emptyRow);
          return;
        }
        for (const tp of topics) tpTbody.appendChild(buildTopicSheetRow(tp));
      },
    };
  };
})();
