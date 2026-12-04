// Strict DOM-only user media preferences controller for /portal/media (DOM APIs only, no raw HTML string sinks).
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  globalThis.initMediaPage = function initMediaPage(deps) {
    const { apiJson, setBanner, confirmModal } = deps;
    const withButtonBusy = (btn, busyText, fn) => {
      const helper =
        (deps && deps.withButtonBusy) ||
        (globalThis.BaoPortalCommon && globalThis.BaoPortalCommon.withButtonBusy);
      return typeof helper === "function" ? helper(btn, busyText, fn) : fn();
    };
    const statusEl = document.getElementById("media-status");
    const mcStatusEl = document.getElementById("mc-inline-status");
    const chForm = document.getElementById("media-channel-form");
    const chInput = document.getElementById("mc-input");
    const chAlias = document.getElementById("mc-alias");
    const chPinned = document.getElementById("mc-pinned");
    const previewBtn = document.getElementById("mc-preview-btn");
    const addChBtn = document.getElementById("mc-add-btn");
    const openSearchBtn = document.getElementById("mc-open-search-btn");
    const chList = document.getElementById("media-channels-list");
    const previewBox = document.getElementById("media-preview-box");
    const subscribedIds = new Set();
    let activeSearchModal = null;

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

    const blForm = document.getElementById("media-block-form");
    const blType = document.getElementById("mb-type");
    const blPattern = document.getElementById("mb-pattern");
    const blLabel = document.getElementById("mb-label");
    const blList = document.getElementById("media-blocks-list");

    function setChannelFeedback(msg, isError = false) {
      setBanner(mcStatusEl, msg, isError);
      setBanner(statusEl, msg, isError);
    }

    function clearPreview() {
      if (!previewBox) return;
      previewBox.classList.add("hidden");
      previewBox.replaceChildren();
    }

    function renderPreview(channel, videos) {
      if (!previewBox) return;
      previewBox.classList.remove("hidden");
      previewBox.replaceChildren();
      const chName = channel.title || channel.channel_id || "YouTube 頻道";
      const list = Array.isArray(videos) ? videos : [];
      previewBox.appendChild(el("h3", null, `找到頻道：「${chName}」（近期 ${list.length} 部影片）`));
      const details = el("details", "legacy-details section-gap-sm");
      details.appendChild(el("summary", null, "檢視頻道近期影片與技術詳細資料"));
      if (channel.channel_id || channel.channel_handle) {
        const meta = [channel.channel_handle, channel.channel_id].filter(Boolean).join(" · ");
        details.appendChild(el("p", "muted section-gap-sm", `頻道識別資料：${meta}`));
      }
      if (!list.length) {
        details.appendChild(el("p", "muted section-gap-sm", "此頻道目前尚未讀取到公開最新影片。"));
      } else {
        const ul = el("ul", "queue-tracks section-gap-sm");
        for (const v of list) {
          ul.appendChild(el("li", null, `${v.title || v.video_id} (${v.video_id})`));
        }
        details.appendChild(ul);
      }
      previewBox.appendChild(details);
    }

    function renderChannels(channels) {
      subscribedIds.clear();
      for (const item of channels) {
        if (item && item.channel_id) subscribedIds.add(item.channel_id);
      }
      chList.replaceChildren();
      if (!channels.length) {
        chList.appendChild(el("p", "muted", "尚未加入常聽頻道。"));
        return;
      }
      for (const ch of channels) {
        const row = el("div", "queue-row");
        const head = el("div", "queue-row-head");
        const info = el("div");
        info.appendChild(el("strong", null, ch.title || ch.channel_id));
        const friendlyParts = [];
        if (ch.alias) friendlyParts.push(`呼叫別名：${ch.alias}`);
        if (ch.channel_handle) friendlyParts.push(ch.channel_handle);
        if (friendlyParts.length) {
          info.appendChild(el("span", "muted", ` · ${friendlyParts.join(" · ")}`));
        }

        const actions = el("div", "actions");
        const pinBtn = el("button", ch.pinned ? "btn btn-sm btn-primary" : "btn btn-sm", ch.pinned ? "已設最愛" : "設為最愛");
        pinBtn.type = "button";
        pinBtn.addEventListener("click", async () => {
          setChannelFeedback("");
          await withButtonBusy(pinBtn, "更新中…", async () => {
            try {
              await apiJson(`/api/portal/media/channels/${encodeURIComponent(ch.id)}`, {
                method: "PATCH",
                body: { pinned: !ch.pinned },
              });
              setChannelFeedback(!ch.pinned ? "已設為最愛頻道。" : "已取消最愛頻道。");
              await loadPrefs();
            } catch (err) {
              setChannelFeedback(err.message || "更新最愛狀態失敗", true);
            }
          });
        });

        const rssBtn = el("button", "btn btn-sm", "查看近期影片");
        rssBtn.type = "button";
        rssBtn.addEventListener("click", async () => {
          setChannelFeedback("");
          clearPreview();
          await withButtonBusy(rssBtn, "查詢中…", async () => {
            try {
              const data = await apiJson(`/api/portal/media/channels/${encodeURIComponent(ch.id)}/preview`);
              const videos = data.videos || [];
              renderPreview(data.channel || ch, videos);
              setChannelFeedback(`已載入「${(data.channel || ch).title || ch.channel_id}」，共 ${videos.length} 部近期影片。`);
            } catch (err) {
              setChannelFeedback(err.message || "無法取得頻道影片清單，請稍後再試。", true);
            }
          });
        });

        const delBtn = el("button", "btn btn-sm btn-danger", "刪除");
        delBtn.type = "button";
        delBtn.addEventListener("click", async () => {
          const ok = await confirmModal("刪除常聽頻道", `確定要移除 ${ch.title || ch.channel_id} 嗎？`);
          if (!ok) return;
          setChannelFeedback("");
          await withButtonBusy(delBtn, "刪除中…", async () => {
            try {
              await apiJson(`/api/portal/media/channels/${encodeURIComponent(ch.id)}`, { method: "DELETE" });
              setChannelFeedback("已刪除常聽頻道。");
              await loadPrefs();
            } catch (err) {
              setChannelFeedback(err.message || "刪除頻道失敗", true);
            }
          });
        });

        actions.appendChild(pinBtn);
        actions.appendChild(rssBtn);
        actions.appendChild(delBtn);
        head.appendChild(info);
        head.appendChild(actions);
        row.appendChild(head);
        chList.appendChild(row);
      }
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
      tpTbody = document.createElement("tbody");
      tpTbody.id = "media-topics-tbody";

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

    function buildTopicSheetRow(tp) {
      const tr = el("tr", "alarm-row topic-row");
      tr.setAttribute("data-topic-id", String(tp.id || ""));
      const saved = {
        pinned: Boolean(tp.pinned),
        topic_name: String(tp.topic_name || ""),
        query_text: String(tp.query_text || ""),
        min_duration_s: Number(tp.min_duration_s || 0),
        max_duration_s: Number(tp.max_duration_s || 0),
        skip_live: tp.skip_live !== false,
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
      const delBtn = el("button", "btn btn-sm btn-danger topic-del-btn", "刪除");
      delBtn.type = "button";
      actWrap.appendChild(cellStatus);
      actWrap.appendChild(delBtn);

      for (const [cls, child] of [["col-pin", cbPin], ["col-tname", nameInp], ["col-tquery", queryInp], ["col-tdur", minInp], ["col-tdur", maxInp], ["col-skip", cbSkip], ["col-act", actWrap]]) {
        const td = el("td", cls);
        td.appendChild(child);
        tr.appendChild(td);
      }

      function setRowState(kind, labelText) {
        tr.classList.remove("is-err");
        if (kind === "err") tr.classList.add("is-err");
        cellStatus.className = "alarm-cell-status" + (kind ? ` is-${kind}` : "");
        cellStatus.textContent = labelText;
      }

      let reqSeq = 0;
      let inflightKey = "";

      async function patchTopic(fields, rollbackFn) {
        const curReq = ++reqSeq;
        setRowState("saving", "儲存中…");
        setBanner(statusEl, "");
        try {
          const res = await apiJson(`/api/portal/media/topics/${encodeURIComponent(tp.id)}`, { method: "PATCH", body: fields });
          const updated = (res && res.topic) || null;
          if (updated && curReq === reqSeq) {
            saved.pinned = Boolean(updated.pinned);
            saved.topic_name = String(updated.topic_name || saved.topic_name);
            saved.query_text = String(updated.query_text || saved.query_text);
            saved.min_duration_s = Number(updated.min_duration_s || 0);
            saved.max_duration_s = Number(updated.max_duration_s || 0);
            saved.skip_live = updated.skip_live !== false;
            cbPin.checked = saved.pinned;
            cbSkip.checked = saved.skip_live;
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
          const prev = saved[key];
          const next = Boolean(cb.checked);
          return next === prev ? undefined : patchTopic({ [key]: next }, () => { cb.checked = prev; });
        });
      }

      async function commitText(inp, fieldKey, emptyMsg) {
        const nextVal = String(inp.value || "").trim();
        const prevVal = saved[fieldKey];
        if (!nextVal) {
          inp.value = prevVal;
          setRowState("err", "⚠ 失敗");
          setBanner(statusEl, emptyMsg, true);
          return false;
        }
        if (nextVal === prevVal) {
          inp.value = prevVal;
          setRowState("saved", "✓ 已存");
          return true;
        }
        const opKey = `${fieldKey}:${nextVal}`;
        if (inflightKey === opKey) return false;
        inflightKey = opKey;
        try {
          return await patchTopic({ [fieldKey]: nextVal }, () => { inp.value = prevVal; });
        } finally {
          if (inflightKey === opKey) inflightKey = "";
        }
      }
      bindExcelCell(nameInp, () => commitText(nameInp, "topic_name", "主題名稱不可為空。"), () => { nameInp.value = saved.topic_name; setRowState("saved", "✓ 已存"); });
      bindExcelCell(queryInp, () => commitText(queryInp, "query_text", "搜尋關鍵字不可為空。"), () => { queryInp.value = saved.query_text; setRowState("saved", "✓ 已存"); });

      async function commitDurations() {
        const nextMin = parseDurationCell(minInp.value);
        const nextMax = parseDurationCell(maxInp.value);
        if (nextMin === null || nextMax === null) {
          setRowState("err", "⚠ 失敗");
          setBanner(statusEl, "秒數必須為 0 到 86400 之間的整數。", true);
          return false;
        }
        if (nextMax > 0 && nextMin > nextMax) {
          setRowState("err", "⚠ 失敗");
          setBanner(statusEl, "最短秒數不可大於最長秒數（最長填 0 代表不限）。", true);
          return false;
        }
        if (nextMin === saved.min_duration_s && nextMax === saved.max_duration_s) {
          minInp.value = String(saved.min_duration_s);
          maxInp.value = String(saved.max_duration_s);
          setRowState("saved", "✓ 已存");
          return true;
        }
        const opKey = `dur:${nextMin}:${nextMax}`;
        if (inflightKey === opKey) return false;
        inflightKey = opKey;
        const prevMin = saved.min_duration_s;
        const prevMax = saved.max_duration_s;
        const payload = {};
        if (nextMin !== prevMin) payload.min_duration_s = nextMin;
        if (nextMax !== prevMax) payload.max_duration_s = nextMax;
        try {
          return await patchTopic(payload, () => { minInp.value = String(prevMin); maxInp.value = String(prevMax); });
        } finally {
          if (inflightKey === opKey) inflightKey = "";
        }
      }
      const revertDur = () => { minInp.value = String(saved.min_duration_s); maxInp.value = String(saved.max_duration_s); setRowState("saved", "✓ 已存"); };
      bindExcelCell(minInp, commitDurations, revertDur);
      bindExcelCell(maxInp, commitDurations, revertDur);

      delBtn.addEventListener("click", () => withButtonBusy(delBtn, "刪除中…", async () => {
        try {
          await apiJson(`/api/portal/media/topics/${encodeURIComponent(tp.id)}`, { method: "DELETE" });
          setBanner(statusEl, `已刪除主題「${saved.topic_name}」。`);
          await loadPrefs();
        } catch (err) {
          setBanner(statusEl, err.message || "刪除主題失敗", true);
        }
      }));

      return tr;
    }

    function renderTopics(topics) {
      ensureTopicSheet();
      if (!tpTbody) return;
      tpTbody.replaceChildren();
      if (!topics.length) {
        const emptyRow = el("tr", "topic-empty-row");
        const td = el("td", "muted topic-empty-cell", "尚未建立喜好主題，可直接在下方最後一列輸入並按「+ 新增」。");
        td.setAttribute("colspan", "7");
        emptyRow.appendChild(td);
        tpTbody.appendChild(emptyRow);
        return;
      }
      for (const tp of topics) {
        tpTbody.appendChild(buildTopicSheetRow(tp));
      }
    }

    function renderBlocks(blocks) {
      blList.replaceChildren();
      if (!blocks.length) {
        blList.appendChild(el("p", "muted", "尚未設定封鎖規則。"));
        return;
      }
      for (const b of blocks) {
        const row = el("div", "queue-row");
        const head = el("div", "queue-row-head");
        const info = el("div");
        info.appendChild(el("strong", null, `[${b.block_type === "channel" ? "頻道" : "關鍵字"}] ${b.pattern}`));
        if (b.label) info.appendChild(el("span", "muted", ` · ${b.label}`));
        const delBtn = el("button", "btn btn-sm btn-danger", "移除");
        delBtn.type = "button";
        delBtn.addEventListener("click", async () => {
          await withButtonBusy(delBtn, "移除中…", async () => {
            try {
              await apiJson(`/api/portal/media/blocks/${encodeURIComponent(b.id)}`, { method: "DELETE" });
              setBanner(statusEl, "已移除封鎖規則。");
              await loadPrefs();
            } catch (err) {
              setBanner(statusEl, err.message || "移除封鎖規則失敗", true);
            }
          });
        });
        head.appendChild(info);
        head.appendChild(delBtn);
        row.appendChild(head);
        blList.appendChild(row);
      }
    }

    async function loadPrefs() {
      try {
        const data = await apiJson("/api/portal/media/preferences");
        renderChannels(data.channels || []);
        renderTopics(data.topics || []);
        renderBlocks(data.blocks || []);
      } catch (err) {
        setBanner(statusEl, err.message || "載入媒體偏好失敗", true);
      }
    }

    if (openSearchBtn) {
      openSearchBtn.addEventListener("click", () => openChannelSearchModal());
    }

    function formatSubs(count) {
      if (typeof count !== "number" || !Number.isFinite(count) || count <= 0) return "";
      if (count >= 10000) {
        const wan = count >= 100000 ? Math.round(count / 10000) : (count / 10000).toFixed(1).replace(/\.0$/, "");
        return `${wan} 萬訂閱`;
      }
      return `${count} 訂閱`;
    }

    function buildAvatarNode(item) {
      const titleText = String(item.title || item.channel_id || "Y").trim();
      const initial = titleText ? titleText.slice(0, 1).toUpperCase() : "Y";
      const wrap = el("div");
      const thumb = typeof item.thumbnail === "string" ? item.thumbnail.trim() : "";
      if (thumb.startsWith("https://")) {
        const img = el("img", "ch-avatar");
        img.src = thumb;
        img.alt = "";
        img.addEventListener("error", () => {
          wrap.replaceChildren(el("div", "ch-avatar-fallback", initial));
        });
        wrap.appendChild(img);
        return wrap;
      }
      wrap.appendChild(el("div", "ch-avatar-fallback", initial));
      return wrap;
    }

    function openChannelSearchModal() {
      if (activeSearchModal) return;
      const backdrop = el("div", "modal-backdrop");
      backdrop.id = "mc-search-modal";
      const card = el("div", "modal-card modal-card-wide");
      card.setAttribute("role", "dialog");
      card.setAttribute("aria-modal", "true");

      const head = el("div", "modal-head");
      head.appendChild(el("h3", null, "搜尋 YouTube 頻道"));
      const closeBtn = el("button", "btn btn-sm", "關閉");
      closeBtn.id = "mc-search-close-btn";
      closeBtn.type = "button";
      head.appendChild(closeBtn);
      card.appendChild(head);

      card.appendChild(el("p", "muted", "直接輸入頻道名稱或關鍵字（例：台灣吧、理財達人秀），不需先找網址。"));

      const sForm = el("form", "mc-search-form section-gap-sm");
      sForm.id = "mc-search-form";
      const qInput = el("input");
      qInput.id = "mc-search-query";
      qInput.type = "text";
      qInput.placeholder = "輸入 YouTube 頻道關鍵字…";
      qInput.required = true;
      const searchBtn = el("button", "btn btn-primary", "搜尋頻道");
      searchBtn.id = "mc-search-submit-btn";
      searchBtn.type = "submit";
      sForm.appendChild(qInput);
      sForm.appendChild(searchBtn);
      card.appendChild(sForm);

      const optRow = el("div", "mc-search-opts");
      const aliasInput = el("input");
      aliasInput.id = "mc-search-alias";
      aliasInput.type = "text";
      aliasInput.placeholder = "語音呼叫別名（可選，例如：台灣吧）";
      const pinLabel = el("label");
      const pinInput = el("input");
      pinInput.id = "mc-search-pinned";
      pinInput.type = "checkbox";
      pinLabel.appendChild(pinInput);
      pinLabel.appendChild(document.createTextNode(" 設為最愛頻道"));
      optRow.appendChild(aliasInput);
      optRow.appendChild(pinLabel);
      card.appendChild(optRow);

      const modalStatus = el("div", "status-banner hidden section-gap-sm");
      modalStatus.id = "mc-search-status";
      modalStatus.setAttribute("role", "status");
      modalStatus.setAttribute("aria-live", "polite");
      card.appendChild(modalStatus);

      const resultsBox = el("div", "section-gap-sm");
      resultsBox.id = "mc-search-results";
      card.appendChild(resultsBox);

      backdrop.appendChild(card);
      document.body.appendChild(backdrop);

      function onKeyDown(ev) {
        if (ev && ev.key === "Escape") closeModal();
      }
      function closeModal() {
        if (typeof document.removeEventListener === "function") {
          document.removeEventListener("keydown", onKeyDown);
        }
        if (typeof backdrop.remove === "function") backdrop.remove();
        activeSearchModal = null;
      }

      closeBtn.addEventListener("click", closeModal);
      backdrop.addEventListener("click", (ev) => {
        if (ev && ev.target === backdrop) closeModal();
      });
      if (typeof document.addEventListener === "function") {
        document.addEventListener("keydown", onKeyDown);
      }

      function renderSearchResults(items) {
        resultsBox.replaceChildren();
        if (!items.length) {
          resultsBox.appendChild(el("p", "muted", "找不到相符的 YouTube 頻道，請換個關鍵字試試。"));
          return;
        }
        for (const ch of items) {
          const row = el("div", "queue-row");
          const top = el("div", "mc-res-head");
          top.appendChild(buildAvatarNode(ch));

          const meta = el("div", "mc-res-meta");
          meta.appendChild(el("strong", null, ch.title || ch.channel_id));
          const metaParts = [];
          if (ch.channel_handle) metaParts.push(ch.channel_handle);
          else metaParts.push(ch.channel_id);
          const subsTxt = formatSubs(ch.subscriber_count);
          if (subsTxt) metaParts.push(subsTxt);
          meta.appendChild(el("div", "muted", metaParts.join(" · ")));
          const snippet = ch.sample_video_title ? `代表影片：${ch.sample_video_title}` : ch.description || "";
          if (snippet) meta.appendChild(el("div", "mc-res-snippet", snippet));

          const rowPreview = el("div", "section-gap-sm hidden");
          const actions = el("div", "actions section-gap-sm");

          const prevBtn = el("button", "btn btn-sm", "預覽近期影片");
          prevBtn.type = "button";
          prevBtn.addEventListener("click", async () => {
            setBanner(modalStatus, "");
            await withButtonBusy(prevBtn, "載入中…", async () => {
              try {
                const pdata = await apiJson("/api/portal/media/channels/resolve", {
                  method: "POST",
                  body: { input: ch.channel_id, preview: true, save: false },
                });
                const vids = Array.isArray(pdata.videos) ? pdata.videos : [];
                rowPreview.classList.remove("hidden");
                rowPreview.replaceChildren();
                if (!vids.length) {
                  rowPreview.appendChild(el("p", "muted", "目前尚未讀取到公開最新影片。"));
                } else {
                  const ul = el("ul", "queue-tracks");
                  for (const v of vids.slice(0, 5)) {
                    ul.appendChild(el("li", null, `${v.title || v.video_id} (${v.video_id})`));
                  }
                  rowPreview.appendChild(ul);
                }
              } catch (err) {
                setBanner(modalStatus, err.message || "無法載入近期影片", true);
              }
            });
          });

          const isSub = subscribedIds.has(ch.channel_id);
          const subBtn = el("button", isSub ? "btn btn-sm" : "btn btn-sm btn-primary", isSub ? "已加入" : "加入常聽頻道");
          subBtn.type = "button";
          if (isSub) subBtn.disabled = true;
          subBtn.addEventListener("click", async () => {
            if (subscribedIds.has(ch.channel_id)) return;
            setBanner(modalStatus, "");
            let markSubscribed = false;
            await withButtonBusy(subBtn, "加入中…", async () => {
              try {
                await apiJson("/api/portal/media/channels", {
                  method: "POST",
                  body: {
                    channel_id: ch.channel_id,
                    channel_handle: ch.channel_handle || "",
                    title: ch.title || ch.channel_id,
                    alias: (aliasInput.value || "").trim(),
                    pinned: !!pinInput.checked,
                  },
                });
                subscribedIds.add(ch.channel_id);
                markSubscribed = true;
                aliasInput.value = "";
                const addedMsg = `已加入常聽頻道：「${ch.title || ch.channel_id}」。`;
                setBanner(modalStatus, addedMsg);
                setChannelFeedback(addedMsg);
                await loadPrefs();
              } catch (err) {
                if (err && err.status === 409) {
                  subscribedIds.add(ch.channel_id);
                  markSubscribed = true;
                  setBanner(modalStatus, "此頻道已在您的常聽清單中。");
                  await loadPrefs();
                } else {
                  setBanner(modalStatus, err.message || "加入頻道失敗", true);
                }
              }
            });
            if (markSubscribed) {
              subBtn.textContent = "已加入";
              subBtn.className = "btn btn-sm";
              subBtn.disabled = true;
            }
          });

          actions.appendChild(prevBtn);
          actions.appendChild(subBtn);
          meta.appendChild(actions);
          meta.appendChild(rowPreview);
          top.appendChild(meta);
          row.appendChild(top);
          resultsBox.appendChild(row);
        }
      }

      sForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const q = (qInput.value || "").trim();
        setBanner(modalStatus, "");
        if (!q) {
          setBanner(modalStatus, "請先輸入要搜尋的頻道名稱或關鍵字。", true);
          return;
        }
        await withButtonBusy(searchBtn, "搜尋中…", async () => {
          try {
            const sdata = await apiJson("/api/portal/media/channels/search", {
              method: "POST",
              body: { query: q, limit: 6 },
            });
            const hits = Array.isArray(sdata.results) ? sdata.results : [];
            renderSearchResults(hits);
            setBanner(modalStatus, hits.length ? `找到 ${hits.length} 個相關頻道。` : "找不到相符頻道。", !hits.length);
          } catch (err) {
            resultsBox.replaceChildren();
            setBanner(modalStatus, err.message || "搜尋頻道失敗，請稍後再試。", true);
          }
        });
      });

      const preset = (chInput && chInput.value ? chInput.value : "").trim();
      if (preset && !preset.startsWith("http") && !preset.startsWith("UC")) {
        qInput.value = preset.replace(/^@/, "");
      }
      if (typeof qInput.focus === "function") qInput.focus();
      activeSearchModal = closeModal;
    }

    if (previewBtn) {
      previewBtn.addEventListener("click", async () => {
        const raw = (chInput.value || "").trim();
        setChannelFeedback("");
        clearPreview();
        if (!raw) {
          setChannelFeedback("請先貼上 YouTube 頻道網址，或輸入 @頻道名稱。", true);
          return;
        }
        await withButtonBusy(previewBtn, "正在查找頻道…", async () => {
          try {
            const data = await apiJson("/api/portal/media/channels/resolve", {
              method: "POST",
              body: { input: raw, preview: true, save: false },
            });
            const ch = data.channel || {};
            const videos = data.videos || [];
            const title = ch.title || ch.channel_handle || ch.channel_id || raw;
            renderPreview(ch, videos);
            setChannelFeedback(`找到「${title}」（近期 ${videos.length} 部影片），可直接按「加入常聽頻道」。`);
          } catch (err) {
            const detail = err && err.message ? `（${err.message}）` : "";
            setChannelFeedback(`找不到這個 YouTube 頻道，請確認網址或 @頻道名稱是否正確${detail}`, true);
          }
        });
      });
    }

    if (chForm) {
      const chSubmitBtn =
        addChBtn || (typeof chForm.querySelector === "function" ? chForm.querySelector('button[type="submit"]') : null);
      chForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        setChannelFeedback("");
        await withButtonBusy(chSubmitBtn, "儲存中…", async () => {
          try {
            await apiJson("/api/portal/media/channels", {
              method: "POST",
              body: {
                input: (chInput.value || "").trim(),
                alias: (chAlias.value || "").trim(),
                pinned: !!chPinned.checked,
              },
            });
            chInput.value = "";
            chAlias.value = "";
            chPinned.checked = false;
            setChannelFeedback("已加入常聽頻道。");
            await loadPrefs();
          } catch (err) {
            setChannelFeedback(err.message || "新增頻道失敗", true);
          }
        });
      });
    }

    ensureTopicSheet();

    if (tpForm) {
      tpForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        setBanner(statusEl, "");
        const minD = parseDurationCell(tpMinDur ? tpMinDur.value : 0);
        const maxD = parseDurationCell(tpMaxDur ? tpMaxDur.value : 0);
        if (minD === null || maxD === null) {
          setBanner(statusEl, "秒數必須為 0 到 86400 之間的整數。", true);
          return;
        }
        if (maxD > 0 && minD > maxD) {
          setBanner(statusEl, "最短秒數不可大於最長秒數（最長填 0 代表不限）。", true);
          return;
        }
        const submitBtn = tpAddBtn || (typeof tpForm.querySelector === "function" ? tpForm.querySelector('button[type="submit"]') : null);
        await withButtonBusy(submitBtn, "儲存中…", async () => {
          try {
            await apiJson("/api/portal/media/topics", {
              method: "POST",
              body: {
                topic_name: (tpName.value || "").trim(),
                query_text: (tpQuery.value || "").trim(),
                min_duration_s: minD,
                max_duration_s: maxD,
                skip_live: !!(tpSkipLive && tpSkipLive.checked),
                pinned: !!(tpPinned && tpPinned.checked),
              },
            });
            tpName.value = "";
            tpQuery.value = "";
            if (tpMinDur) tpMinDur.value = "0";
            if (tpMaxDur) tpMaxDur.value = "0";
            if (tpSkipLive) tpSkipLive.checked = true;
            if (tpPinned) tpPinned.checked = false;
            setBanner(statusEl, "已新增主題預設。");
            await loadPrefs();
          } catch (err) {
            setBanner(statusEl, err.message || "新增主題失敗", true);
          }
        });
      });
    }

    if (blForm) {
      const blSubmitBtn =
        typeof blForm.querySelector === "function" ? blForm.querySelector('button[type="submit"]') : null;
      blForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        setBanner(statusEl, "");
        await withButtonBusy(blSubmitBtn, "儲存中…", async () => {
          try {
            await apiJson("/api/portal/media/blocks", {
              method: "POST",
              body: {
                block_type: blType.value,
                pattern: (blPattern.value || "").trim(),
                label: (blLabel.value || "").trim(),
              },
            });
            blPattern.value = "";
            blLabel.value = "";
            setBanner(statusEl, "已新增封鎖規則。");
            await loadPrefs();
          } catch (err) {
            setBanner(statusEl, err.message || "新增封鎖規則失敗", true);
          }
        });
      });
    }

    loadPrefs();
  };
})();
