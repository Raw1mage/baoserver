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
    const chList = document.getElementById("media-channels-list");
    const previewBox = document.getElementById("media-preview-box");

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
      previewBox.appendChild(
        el("h3", null, `Atom RSS 最新節目預覽：${channel.title || channel.channel_id} (${channel.channel_id})`)
      );
      if (!videos || !videos.length) {
        previewBox.appendChild(el("p", "muted", "該頻道目前無法讀取公開 RSS 節目或尚未上架影片。"));
        return;
      }
      const ul = el("ul", "queue-tracks");
      for (const v of videos) {
        ul.appendChild(el("li", null, `${v.title || v.video_id} (${v.video_id})`));
      }
      previewBox.appendChild(ul);
    }

    function renderChannels(channels) {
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
        const metaParts = [ch.channel_id];
        if (ch.channel_handle) metaParts.push(ch.channel_handle);
        if (ch.alias) metaParts.push(`別名：${ch.alias}`);
        info.appendChild(el("span", "muted", ` · ${metaParts.join(" · ")}`));

        const actions = el("div", "actions");
        const pinBtn = el("button", ch.pinned ? "btn btn-sm btn-primary" : "btn btn-sm", ch.pinned ? "已釘選" : "釘選");
        pinBtn.type = "button";
        pinBtn.addEventListener("click", async () => {
          setChannelFeedback("");
          await withButtonBusy(pinBtn, "更新中…", async () => {
            try {
              await apiJson(`/api/portal/media/channels/${encodeURIComponent(ch.id)}`, {
                method: "PATCH",
                body: { pinned: !ch.pinned },
              });
              setChannelFeedback(!ch.pinned ? "已釘選頻道。" : "已取消釘選頻道。");
              await loadPrefs();
            } catch (err) {
              setChannelFeedback(err.message || "更新釘選狀態失敗", true);
            }
          });
        });

        const rssBtn = el("button", "btn btn-sm", "RSS 預覽");
        rssBtn.type = "button";
        rssBtn.addEventListener("click", async () => {
          setChannelFeedback("");
          clearPreview();
          await withButtonBusy(rssBtn, "載入中…", async () => {
            try {
              const data = await apiJson(`/api/portal/media/channels/${encodeURIComponent(ch.id)}/preview`);
              const videos = data.videos || [];
              renderPreview(data.channel || ch, videos);
              setChannelFeedback(`已載入 RSS 預覽，共 ${videos.length} 筆最新節目。`);
            } catch (err) {
              setChannelFeedback(err.message || "載入頻道預覽失敗", true);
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

    if (previewBtn) {
      previewBtn.addEventListener("click", async () => {
        const raw = (chInput.value || "").trim();
        setChannelFeedback("");
        clearPreview();
        if (!raw) {
          setChannelFeedback("請先輸入頻道網址、@handle 或 UC... ID。", true);
          return;
        }
        await withButtonBusy(previewBtn, "解析中…", async () => {
          try {
            const data = await apiJson("/api/portal/media/channels/resolve", {
              method: "POST",
              body: { input: raw, preview: true, save: false },
            });
            const ch = data.channel || {};
            const videos = data.videos || [];
            renderPreview(ch, videos);
            setChannelFeedback(`已解析頻道「${ch.title || ch.channel_id || raw}」，共 ${videos.length} 筆最新節目。`);
          } catch (err) {
            setChannelFeedback(err.message || "解析頻道失敗", true);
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
