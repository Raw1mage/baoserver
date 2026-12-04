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
    const tpName = document.getElementById("mt-name");
    const tpQuery = document.getElementById("mt-query");
    const tpMinDur = document.getElementById("mt-min-dur");
    const tpMaxDur = document.getElementById("mt-max-dur");
    const tpSkipLive = document.getElementById("mt-skip-live");
    const tpPinned = document.getElementById("mt-pinned");
    const tpList = document.getElementById("media-topics-list");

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

    function renderTopics(topics) {
      tpList.replaceChildren();
      if (!topics.length) {
        tpList.appendChild(el("p", "muted", "尚未建立喜好主題。"));
        return;
      }
      for (const tp of topics) {
        const row = el("div", "queue-row");
        const head = el("div", "queue-row-head");
        const info = el("div");
        info.appendChild(el("strong", null, tp.topic_name));
        info.appendChild(
          el(
            "span",
            "muted",
            ` · 關鍵字：「${tp.query_text}」 · ${tp.min_duration_s || 0}s–${tp.max_duration_s || "不限"}s`
          )
        );
        const delBtn = el("button", "btn btn-sm btn-danger", "刪除");
        delBtn.type = "button";
        delBtn.addEventListener("click", async () => {
          await withButtonBusy(delBtn, "刪除中…", async () => {
            try {
              await apiJson(`/api/portal/media/topics/${encodeURIComponent(tp.id)}`, { method: "DELETE" });
              setBanner(statusEl, "已刪除主題預設。");
              await loadPrefs();
            } catch (err) {
              setBanner(statusEl, err.message || "刪除主題失敗", true);
            }
          });
        });
        head.appendChild(info);
        head.appendChild(delBtn);
        row.appendChild(head);
        tpList.appendChild(row);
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

    if (tpForm) {
      const tpSubmitBtn =
        typeof tpForm.querySelector === "function" ? tpForm.querySelector('button[type="submit"]') : null;
      tpForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        setBanner(statusEl, "");
        await withButtonBusy(tpSubmitBtn, "儲存中…", async () => {
          try {
            await apiJson("/api/portal/media/topics", {
              method: "POST",
              body: {
                topic_name: (tpName.value || "").trim(),
                query_text: (tpQuery.value || "").trim(),
                min_duration_s: Number(tpMinDur.value || 0),
                max_duration_s: Number(tpMaxDur.value || 0),
                skip_live: !!tpSkipLive.checked,
                pinned: !!tpPinned.checked,
              },
            });
            tpName.value = "";
            tpQuery.value = "";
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
