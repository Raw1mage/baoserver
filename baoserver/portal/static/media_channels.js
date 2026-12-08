/* Favorite YouTube channels CRUD, Atom RSS preview & Channel Search Modal (A63). */
(function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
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
      img.addEventListener("error", () => wrap.replaceChildren(el("div", "ch-avatar-fallback", initial)));
      wrap.appendChild(img);
      return wrap;
    }
    wrap.appendChild(el("div", "ch-avatar-fallback", initial));
    return wrap;
  }

  globalThis.initMediaChannels = function initMediaChannels(ctx) {
    const { statusEl, apiJson, setBanner, confirmModal, withButtonBusy, onReload, getActiveDevid, onPlaylistMutated } = ctx;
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

    function setChannelFeedback(msg, isError = false) {
      setBanner(mcStatusEl, msg, isError);
      setBanner(statusEl, msg, isError);
    }

    function clearPreview() {
      if (!previewBox) return;
      previewBox.classList.add("hidden");
      previewBox.replaceChildren();
    }

    async function renderPreview(channel, videos) {
      if (!previewBox) return;
      previewBox.hidden = false;
      previewBox.classList.remove("hidden");
      previewBox.replaceChildren();
      const chName = channel.title || channel.channel_id || "YouTube 頻道";
      const list = Array.isArray(videos) ? videos : [];
      const head = el("div", "card-head");
      head.appendChild(el("h3", null, `找到頻道：「${chName}」（近期 ${list.length} 部影片）`));
      const hideBtn = Object.assign(el("button", "btn btn-sm", "收合清單"), { type: "button" });
      hideBtn.addEventListener("click", clearPreview);
      head.appendChild(hideBtn);
      previewBox.appendChild(head);
      if (channel.channel_id || channel.channel_handle) {
        previewBox.appendChild(el("p", "muted section-gap-sm", `頻道識別資料：${[channel.channel_handle, channel.channel_id].filter(Boolean).join(" · ")}`));
      }
      if (!list.length) {
        previewBox.appendChild(el("p", "muted section-gap-sm", "此頻道目前尚未讀取到公開最新影片。"));
        if (typeof previewBox.scrollIntoView === "function") previewBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
        return;
      }

      let playlists = [];
      try {
        const plRes = await apiJson("/api/portal/playlists");
        playlists = Array.isArray(plRes.playlists) ? plRes.playlists : [];
      } catch (_) { playlists = []; }

      const toTrack = (v) => ({
        video_id: v.video_id, title: v.title || v.video_id, author: v.author || chName,
        author_id: v.author_id || channel.channel_id || "", length_seconds: Number(v.length_seconds || 0),
        thumbnail: v.thumbnail || `https://i.ytimg.com/vi/${v.video_id}/hqdefault.jpg`,
      });
      const mappedTracks = list.map(toTrack), selectedIdx = new Set();
      const batchBar = el("div", "preview-batch-bar"), selAllLbl = el("label", "media-inline-check");
      const selAllCb = Object.assign(el("input"), { id: "mc-preview-select-all", type: "checkbox" });
      selAllLbl.appendChild(selAllCb); selAllLbl.appendChild(document.createTextNode(" 全選／取消全選"));
      const plSelect = Object.assign(el("select"), { id: "mc-preview-pl-select" });
      if (!playlists.length) {
        plSelect.appendChild(Object.assign(el("option", null, "尚無播放清單（請先至「播放清單」建立）"), { value: "" }));
      } else {
        for (const p of playlists) plSelect.appendChild(Object.assign(el("option", null, p.name), { value: p.playlist_id }));
        plSelect.value = playlists[0].playlist_id;
      }
      const addItemsToPlaylist = async (items, triggerBtn) => {
        const pid = String(plSelect.value || "").trim();
        if (!pid) { setChannelFeedback("請先建立或選擇目標播放清單。", true); return; }
        const isIcon = Boolean(triggerBtn && triggerBtn.classList && (triggerBtn.classList.contains("btn-icon") || triggerBtn.classList.contains("btn-icon-only")));
        await withButtonBusy(triggerBtn, isIcon ? null : "加入中…", async () => {
          try {
            const res = await apiJson(`/api/portal/playlists/${encodeURIComponent(pid)}/items`, { method: "POST", body: { items } });
            setChannelFeedback(`已加入 ${res.added_count ?? items.length} 部影片至播放清單。`);
            if (typeof onPlaylistMutated === "function") await onPlaylistMutated(pid);
          } catch (err) {
            setChannelFeedback(err.message || "加入播放清單失敗", true);
          }
        });
      };

      const batchAddBtn = Object.assign(el("button", "btn btn-sm btn-primary", "+ 已選加入播放清單"), { id: "mc-preview-batch-add-btn", type: "button", disabled: !playlists.length });
      batchAddBtn.addEventListener("click", () => {
        const picks = Array.from(selectedIdx).sort((a, b) => a - b).map((idx) => mappedTracks[idx]).filter(Boolean);
        if (!picks.length) { setChannelFeedback("請先勾選至少一部近期影片。", true); return; }
        return addItemsToPlaylist(picks, batchAddBtn);
      });
      for (const n of [selAllLbl, plSelect, batchAddBtn]) batchBar.appendChild(n);
      previewBox.appendChild(batchBar);

      const rowCbs = [];
      const rowsWrap = el("div", "section-gap-sm");
      list.forEach((v, idx) => {
        const tr = mappedTracks[idx];
        const row = el("div", "preview-track-row");
        const meta = el("div", "preview-track-meta");
        const cb = Object.assign(el("input", "mc-track-check"), { type: "checkbox" });
        cb.addEventListener("change", () => {
          if (cb.checked) selectedIdx.add(idx);
          else selectedIdx.delete(idx);
          selAllCb.checked = rowCbs.length > 0 && selectedIdx.size === rowCbs.length;
        });
        rowCbs.push(cb);
        meta.appendChild(cb);
        const txtWrap = el("div");
        txtWrap.appendChild(el("strong", null, tr.title));
        const subParts = [tr.video_id];
        if (v.published) subParts.push(String(v.published).slice(0, 10));
        txtWrap.appendChild(el("div", "muted", subParts.join(" · ")));
        meta.appendChild(txtWrap);

        const acts = el("div", "actions"), ic = globalThis.BaoPortalIcons;
        const setIcBtn = (b, name, lbl) => (ic && typeof ic.setIconButton === "function" ? ic.setIconButton(b, name, lbl, 16) : Object.assign(b, { textContent: lbl || "" }));
        const attachTip = (b, lbl) => {
          if (ic && typeof ic.attachTooltip === "function") return ic.attachTooltip(b, lbl);
          b.setAttribute("aria-label", lbl); b.setAttribute("data-tooltip", lbl); return b;
        };
        const prevPlayBtn = attachTip(setIcBtn(Object.assign(el("button", "btn btn-sm btn-icon btn-icon-only"), { type: "button" }), "headphones", ""), "網頁試聽");
        prevPlayBtn.setAttribute("data-tooltip-align", "end");
        prevPlayBtn.addEventListener("click", () => {
          if (globalThis.BaoStickyPlayer && typeof globalThis.BaoStickyPlayer.playBrowserTrack === "function") {
            globalThis.BaoStickyPlayer.playBrowserTrack(tr, mappedTracks, idx);
          }
        });
        const spkBtn = attachTip(setIcBtn(Object.assign(el("button", "btn btn-sm btn-icon btn-icon-only"), { type: "button" }), "broadcast", ""), "機上播放（投放音箱）");
        spkBtn.setAttribute("data-tooltip-align", "end");
        spkBtn.addEventListener("click", () => withButtonBusy(spkBtn, null, async () => {
          const dock = globalThis.BaoGlobalDock || globalThis.BaoStickyPlayer;
          const dockSel = document.getElementById("dock-dev-select");
          const devid = (typeof getActiveDevid === "function" && getActiveDevid()) || (dock && typeof dock.getActiveDevid === "function" && dock.getActiveDevid()) || (dockSel && dockSel.value) || "";
          if (!devid) { setChannelFeedback("請先在頁面頂端選擇要投放的音箱。", true); return; }
          try {
            const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/playback/play`, {
              method: "POST", body: { tracks: mappedTracks, index: idx, playlist_title: chName },
            });
            const pb = res && res.playback;
            const bootId = (res && res.server_boot_id) || (pb && pb.server_boot_id) || "";
            if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof globalThis.CustomEvent === "function") {
              window.dispatchEvent(new globalThis.CustomEvent("bao:playback-updated", { detail: { devid, playback: pb, server_boot_id: bootId } }));
            } else if (globalThis.BaoGlobalDock && pb) {
              globalThis.BaoGlobalDock.renderSnapshot(pb, bootId);
            }
            setChannelFeedback(`已投放「${tr.title}」至音箱。`);
          } catch (err) {
            setChannelFeedback(err.message || "投放音箱失敗", true);
          } finally {
            setIcBtn(spkBtn, "broadcast", "");
            attachTip(spkBtn, "機上播放（投放音箱）");
          }
        }));
        const addTip = !playlists.length ? "尚無播放清單，請先建立播放清單" : "加入選擇的播放清單";
        const addOneBtn = attachTip(setIcBtn(Object.assign(el("button", "btn btn-sm btn-primary btn-icon btn-icon-only"), { type: "button", disabled: !playlists.length }), "plus", ""), addTip);
        addOneBtn.setAttribute("data-tooltip-align", "end");
        addOneBtn.addEventListener("click", async () => {
          try {
            await addItemsToPlaylist([tr], addOneBtn);
          } finally {
            setIcBtn(addOneBtn, "plus", "");
            attachTip(addOneBtn, addTip);
          }
        });

        for (const b of [prevPlayBtn, spkBtn, addOneBtn]) acts.appendChild(b);
        row.appendChild(meta);
        row.appendChild(acts);
        rowsWrap.appendChild(row);
      });
      selAllCb.addEventListener("change", () => {
        selectedIdx.clear();
        rowCbs.forEach((cb, i) => {
          cb.checked = selAllCb.checked;
          if (selAllCb.checked) selectedIdx.add(i);
        });
      });
      previewBox.appendChild(rowsWrap);
      if (typeof previewBox.scrollIntoView === "function") previewBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }

    function renderChannels(channels) {
      if (!chList) return;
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
        const parts = [];
        if (ch.alias) parts.push(`呼叫別名：${ch.alias}`);
        if (ch.channel_handle) parts.push(ch.channel_handle);
        if (parts.length) info.appendChild(el("span", "muted", ` · ${parts.join(" · ")}`));

        const actions = el("div", "actions");
        const pinBtn = Object.assign(el("button", ch.pinned ? "btn btn-sm btn-primary" : "btn btn-sm", ch.pinned ? "已設最愛" : "設為最愛"), { type: "button" });
        pinBtn.addEventListener("click", () => withButtonBusy(pinBtn, "更新中…", async () => {
          setChannelFeedback("");
          try {
            await apiJson(`/api/portal/media/channels/${encodeURIComponent(ch.id)}`, { method: "PATCH", body: { pinned: !ch.pinned } });
            setChannelFeedback(!ch.pinned ? "已設為最愛頻道。" : "已取消最愛頻道。");
            if (typeof onReload === "function") await onReload();
          } catch (err) {
            setChannelFeedback(err.message || "更新最愛狀態失敗", true);
          }
        }));

        const rssBtn = Object.assign(el("button", "btn btn-sm", "查看近期影片"), { type: "button" });
        rssBtn.addEventListener("click", () => withButtonBusy(rssBtn, "查詢中…", async () => {
          setChannelFeedback("");
          clearPreview();
          try {
            const data = await apiJson(`/api/portal/media/channels/${encodeURIComponent(ch.id)}/preview`);
            const videos = data.videos || [];
            await renderPreview(data.channel || ch, videos);
            setChannelFeedback(`已載入「${(data.channel || ch).title || ch.channel_id}」，共 ${videos.length} 部近期影片。`);
          } catch (err) {
            setChannelFeedback(err.message || "無法取得頻道影片清單，請稍後再試。", true);
          }
        }));

        const delBtn = Object.assign(el("button", "btn btn-sm btn-danger", "刪除"), { type: "button" });
        delBtn.addEventListener("click", async () => {
          if (!await confirmModal("刪除常聽頻道", `確定要移除 ${ch.title || ch.channel_id} 嗎？`)) return;
          setChannelFeedback("");
          await withButtonBusy(delBtn, "刪除中…", async () => {
            try {
              await apiJson(`/api/portal/media/channels/${encodeURIComponent(ch.id)}`, { method: "DELETE" });
              setChannelFeedback("已刪除常聽頻道。");
              if (typeof onReload === "function") await onReload();
            } catch (err) {
              setChannelFeedback(err.message || "刪除頻道失敗", true);
            }
          });
        });

        for (const b of [pinBtn, rssBtn, delBtn]) actions.appendChild(b);
        head.appendChild(info);
        head.appendChild(actions);
        row.appendChild(head);
        chList.appendChild(row);
      }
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
      const closeBtn = Object.assign(el("button", "btn btn-sm", "關閉"), { id: "mc-search-close-btn", type: "button" });
      head.appendChild(closeBtn);
      card.appendChild(head);
      card.appendChild(el("p", "muted", "直接輸入頻道名稱或關鍵字（例：台灣吧、理財達人秀），不需先找網址。"));

      const sForm = el("form", "mc-search-form section-gap-sm");
      sForm.id = "mc-search-form";
      const qInput = Object.assign(el("input"), { id: "mc-search-query", type: "text", placeholder: "輸入 YouTube 頻道關鍵字…", required: true });
      const searchBtn = Object.assign(el("button", "btn btn-primary", "搜尋頻道"), { id: "mc-search-submit-btn", type: "submit" });
      sForm.appendChild(qInput);
      sForm.appendChild(searchBtn);
      card.appendChild(sForm);

      const optRow = el("div", "mc-search-opts");
      const aliasInput = Object.assign(el("input"), { id: "mc-search-alias", type: "text", placeholder: "語音呼叫別名（可選，例如：台灣吧）" });
      const pinLabel = el("label");
      const pinInput = Object.assign(el("input"), { id: "mc-search-pinned", type: "checkbox" });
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

      const onKeyDown = (ev) => { if (ev && ev.key === "Escape") closeModal(); };
      function closeModal() {
        if (typeof document.removeEventListener === "function") document.removeEventListener("keydown", onKeyDown);
        if (typeof backdrop.remove === "function") backdrop.remove();
        activeSearchModal = null;
      }
      closeBtn.addEventListener("click", closeModal);
      backdrop.addEventListener("click", (ev) => { if (ev && ev.target === backdrop) closeModal(); });
      if (typeof document.addEventListener === "function") document.addEventListener("keydown", onKeyDown);

      function renderSearchResults(items) {
        resultsBox.replaceChildren();
        if (!items.length) { resultsBox.appendChild(el("p", "muted", "找不到相符的 YouTube 頻道，請換個關鍵字試試。")); return; }
        for (const ch of items) {
          const row = el("div", "queue-row");
          const top = el("div", "mc-res-head");
          top.appendChild(buildAvatarNode(ch));
          const meta = el("div", "mc-res-meta");
          meta.appendChild(el("strong", null, ch.title || ch.channel_id));
          const subsTxt = formatSubs(ch.subscriber_count);
          const metaParts = [ch.channel_handle || ch.channel_id, subsTxt].filter(Boolean);
          meta.appendChild(el("div", "muted", metaParts.join(" · ")));
          const snippet = ch.sample_video_title ? `代表影片：${ch.sample_video_title}` : ch.description || "";
          if (snippet) meta.appendChild(el("div", "mc-res-snippet", snippet));

          const rowPreview = el("div", "section-gap-sm hidden");
          const actions = el("div", "actions section-gap-sm");
          const prevBtn = Object.assign(el("button", "btn btn-sm", "預覽近期影片"), { type: "button" });
          prevBtn.addEventListener("click", () => withButtonBusy(prevBtn, "載入中…", async () => {
            setBanner(modalStatus, "");
            try {
              const pdata = await apiJson("/api/portal/media/channels/resolve", { method: "POST", body: { input: ch.channel_id, preview: true, save: false } });
              const vids = Array.isArray(pdata.videos) ? pdata.videos : [];
              rowPreview.classList.remove("hidden");
              rowPreview.replaceChildren();
              if (!vids.length) rowPreview.appendChild(el("p", "muted", "目前尚未讀取到公開最新影片。"));
              else {
                const ul = el("ul", "queue-tracks");
                for (const v of vids.slice(0, 5)) ul.appendChild(el("li", null, `${v.title || v.video_id} (${v.video_id})`));
                rowPreview.appendChild(ul);
              }
            } catch (err) {
              setBanner(modalStatus, err.message || "無法載入近期影片", true);
            }
          }));

          const isSub = subscribedIds.has(ch.channel_id);
          const subBtn = Object.assign(el("button", isSub ? "btn btn-sm" : "btn btn-sm btn-primary", isSub ? "已加入" : "加入常聽頻道"), { type: "button", disabled: isSub });
          subBtn.addEventListener("click", async () => {
            if (subscribedIds.has(ch.channel_id)) return;
            setBanner(modalStatus, "");
            let ok = false;
            await withButtonBusy(subBtn, "加入中…", async () => {
              try {
                await apiJson("/api/portal/media/channels", {
                  method: "POST",
                  body: { channel_id: ch.channel_id, channel_handle: ch.channel_handle || "", title: ch.title || ch.channel_id, alias: (aliasInput.value || "").trim(), pinned: !!pinInput.checked },
                });
                subscribedIds.add(ch.channel_id); ok = true; aliasInput.value = "";
                const msg = `已加入常聽頻道：「${ch.title || ch.channel_id}」。`;
                setBanner(modalStatus, msg); setChannelFeedback(msg);
                if (typeof onReload === "function") await onReload();
              } catch (err) {
                if (err && err.status === 409) { subscribedIds.add(ch.channel_id); ok = true; setBanner(modalStatus, "此頻道已在您的常聽清單中。"); if (typeof onReload === "function") await onReload(); }
                else setBanner(modalStatus, err.message || "加入頻道失敗", true);
              }
            });
            if (ok) { subBtn.textContent = "已加入"; subBtn.className = "btn btn-sm"; subBtn.disabled = true; }
          });
          actions.appendChild(prevBtn); actions.appendChild(subBtn);
          meta.appendChild(actions); meta.appendChild(rowPreview);
          top.appendChild(meta); row.appendChild(top);
          resultsBox.appendChild(row);
        }
      }

      sForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const q = (qInput.value || "").trim();
        setBanner(modalStatus, "");
        if (!q) { setBanner(modalStatus, "請先輸入要搜尋的頻道名稱或關鍵字。", true); return; }
        await withButtonBusy(searchBtn, "搜尋中…", async () => {
          try {
            const sdata = await apiJson("/api/portal/media/channels/search", { method: "POST", body: { query: q, limit: 6 } });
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
      if (preset && !preset.startsWith("http") && !preset.startsWith("UC")) qInput.value = preset.replace(/^@/, "");
      activeSearchModal = closeModal;
    }

    if (openSearchBtn) openSearchBtn.addEventListener("click", openChannelSearchModal);
    if (previewBtn) {
      previewBtn.addEventListener("click", async () => {
        const raw = (chInput.value || "").trim();
        setChannelFeedback(""); clearPreview();
        if (!raw) { setChannelFeedback("請先貼上 YouTube 頻道網址，或輸入 @頻道名稱。", true); return; }
        await withButtonBusy(previewBtn, "正在查找頻道…", async () => {
          try {
            const data = await apiJson("/api/portal/media/channels/resolve", { method: "POST", body: { input: raw, preview: true, save: false } });
            const ch = data.channel || {}, videos = data.videos || [];
            await renderPreview(ch, videos);
            setChannelFeedback(`找到「${ch.title || ch.channel_handle || ch.channel_id || raw}」（近期 ${videos.length} 部影片），可直接按「加入常聽頻道」。`);
          } catch (err) {
            setChannelFeedback(`找不到這個 YouTube 頻道，請確認網址或 @頻道名稱是否正確${err && err.message ? `（${err.message}）` : ""}`, true);
          }
        });
      });
    }
    if (chForm) {
      const chBtn = addChBtn || (typeof chForm.querySelector === "function" ? chForm.querySelector('button[type="submit"]') : null);
      chForm.addEventListener("submit", async (ev) => {
        ev.preventDefault(); setChannelFeedback("");
        await withButtonBusy(chBtn, "儲存中…", async () => {
          try {
            await apiJson("/api/portal/media/channels", {
              method: "POST",
              body: { input: (chInput.value || "").trim(), alias: (chAlias.value || "").trim(), pinned: !!chPinned.checked },
            });
            chInput.value = ""; chAlias.value = ""; chPinned.checked = false;
            setChannelFeedback("已加入常聽頻道。");
            if (typeof onReload === "function") await onReload();
          } catch (err) {
            setChannelFeedback(err.message || "新增頻道失敗", true);
          }
        });
      });
    }

    return { renderChannels, renderPreview };
  };
})();
