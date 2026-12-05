/* Slim /portal/media coordinator wiring blocklist, channels, topics, and Playback Studio (A63). */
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
      const helper = (deps && deps.withButtonBusy) || (globalThis.BaoPortalCommon && globalThis.BaoPortalCommon.withButtonBusy);
      return typeof helper === "function" ? helper(btn, busyText, fn) : fn();
    };
    const statusEl = document.getElementById("media-status");
    const devSelect = document.getElementById("studio-device-select");
    const blForm = document.getElementById("media-block-form");
    const blType = document.getElementById("mb-type");
    const blPattern = document.getElementById("mb-pattern");
    const blLabel = document.getElementById("mb-label");
    const blList = document.getElementById("media-blocks-list");

    const channelsCtrl = typeof globalThis.initMediaChannels === "function"
      ? globalThis.initMediaChannels({ statusEl, apiJson, setBanner, confirmModal, withButtonBusy, onReload: () => loadPrefs() })
      : null;
    const topicsCtrl = typeof globalThis.initMediaTopics === "function"
      ? globalThis.initMediaTopics({ statusEl, apiJson, setBanner, withButtonBusy, onReload: () => loadPrefs() })
      : null;
    const studioCtrl = typeof globalThis.initPlaybackStudio === "function"
      ? globalThis.initPlaybackStudio({ statusEl, apiJson, setBanner, confirmModal, withButtonBusy, getActiveDevid: () => (devSelect && devSelect.value) || "" })
      : null;

    if (devSelect) {
      devSelect.addEventListener("change", () => {
        if (globalThis.BaoStickyPlayer && typeof globalThis.BaoStickyPlayer.bindDevice === "function") {
          globalThis.BaoStickyPlayer.bindDevice(devSelect.value);
        }
        if (studioCtrl && typeof studioCtrl.onDeviceChange === "function") {
          studioCtrl.onDeviceChange(devSelect.value);
        }
      });
    }

    function renderBlocks(blocks) {
      if (!blList) return;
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
        const delBtn = Object.assign(el("button", "btn btn-sm btn-danger", "移除"), { type: "button" });
        delBtn.addEventListener("click", () => withButtonBusy(delBtn, "移除中…", async () => {
          try {
            await apiJson(`/api/portal/media/blocks/${encodeURIComponent(b.id)}`, { method: "DELETE" });
            setBanner(statusEl, "已移除封鎖規則。");
            await loadPrefs();
          } catch (err) {
            setBanner(statusEl, err.message || "移除封鎖規則失敗", true);
          }
        }));
        head.appendChild(info);
        head.appendChild(delBtn);
        row.appendChild(head);
        blList.appendChild(row);
      }
    }

    async function loadPrefs() {
      try {
        const data = await apiJson("/api/portal/media/preferences");
        if (channelsCtrl) channelsCtrl.renderChannels(data.channels || []);
        if (topicsCtrl) topicsCtrl.renderTopics(data.topics || []);
        renderBlocks(data.blocks || []);
        if (studioCtrl && typeof studioCtrl.onPrefsLoaded === "function") studioCtrl.onPrefsLoaded(data);
      } catch (err) {
        setBanner(statusEl, err.message || "載入媒體偏好失敗", true);
      }
    }

    if (blForm) {
      const blBtn = typeof blForm.querySelector === "function" ? blForm.querySelector('button[type="submit"]') : null;
      blForm.addEventListener("submit", async (ev) => {
        ev.preventDefault(); setBanner(statusEl, "");
        await withButtonBusy(blBtn, "儲存中…", async () => {
          try {
            await apiJson("/api/portal/media/blocks", {
              method: "POST",
              body: { block_type: blType.value, pattern: (blPattern.value || "").trim(), label: (blLabel.value || "").trim() },
            });
            blPattern.value = ""; blLabel.value = "";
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
