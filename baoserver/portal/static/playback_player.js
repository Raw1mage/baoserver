/* Browser <audio> Sticky Mini-Player Bar & Live Speaker Queue Drawer (A63). */
(function () {
  const MODE_LABELS = { sequential: "順序", repeat_all: "全部循環", repeat_one: "單曲循環", shuffle: "隨機" };
  const MODE_ORDER = ["sequential", "repeat_all", "repeat_one", "shuffle"];

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  globalThis.initStickyPlayer = function initStickyPlayer(deps) {
    const host = document.getElementById("playback-mini-player");
    if (!host) return null;
    const { apiJson, setBanner, withButtonBusy } = deps || {};
    const callApi = apiJson || ((u, o) => globalThis.BaoPortalCommon.apiJson(u, o));
    const runBusy = typeof withButtonBusy === "function" ? withButtonBusy : async (_b, _l, fn) => fn();

    let activeDevid = "";
    let currentTrack = null;
    let speakerSnap = { play_state: "stopped", play_mode: "sequential", tracks: [] };
    let browserQueue = [];
    let browserIndex = -1;
    let evtSrc = null;

    host.replaceChildren();
    const metaWrap = el("div", "mini-player-meta");
    const titleEl = el("div", "mini-player-title", "尚未選擇曲目");
    const subEl = el("span", "muted", "");
    metaWrap.appendChild(titleEl);
    metaWrap.appendChild(subEl);

    const audioEl = Object.assign(document.createElement("audio"), { className: "mini-player-audio", controls: true });
    const ctrlWrap = el("div", "actions");
    const prevBtn = Object.assign(el("button", "btn btn-sm", "⏮"), { type: "button", title: "上一首" });
    const nextBtn = Object.assign(el("button", "btn btn-sm", "⏭"), { type: "button", title: "下一首" });
    const modeBtn = Object.assign(el("button", "btn btn-sm", "順序"), { type: "button" });
    const castBtn = Object.assign(el("button", "btn btn-sm btn-primary", "🔊 投放到音箱"), { type: "button" });
    const drawerBtn = Object.assign(el("button", "btn btn-sm", "佇列 (0)"), { type: "button" });
    const hideBtn = Object.assign(el("button", "btn btn-sm btn-icon"), { type: "button", title: "收起播放器" });
    hideBtn.setAttribute("aria-label", "收起播放器");
    const closeSvg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    closeSvg.setAttribute("viewBox", "0 0 24 24");
    closeSvg.setAttribute("width", "16");
    closeSvg.setAttribute("height", "16");
    closeSvg.setAttribute("fill", "none");
    closeSvg.setAttribute("stroke", "currentColor");
    closeSvg.setAttribute("stroke-width", "2.2");
    closeSvg.setAttribute("stroke-linecap", "round");
    closeSvg.setAttribute("aria-hidden", "true");
    const closePath = document.createElementNS("http://www.w3.org/2000/svg", "path");
    closePath.setAttribute("d", "M18 6L6 18M6 6l12 12");
    closeSvg.appendChild(closePath);
    hideBtn.appendChild(closeSvg);
    for (const b of [prevBtn, nextBtn, modeBtn, castBtn, drawerBtn, hideBtn]) ctrlWrap.appendChild(b);

    const drawer = el("div", "card card-compact hidden");
    drawer.id = "speaker-queue-drawer";

    host.appendChild(metaWrap);
    host.appendChild(audioEl);
    host.appendChild(ctrlWrap);
    host.appendChild(drawer);

    function showBar() { host.classList.remove("hidden"); host.hidden = false; }

    function resolvePreferredDevid() {
      const studioSel = document.getElementById("studio-device-select");
      const devSel = document.getElementById("device-select");
      return (studioSel && studioSel.value) || (devSel && devSel.value) || activeDevid || "";
    }

    function renderDrawer() {
      const tracks = Array.isArray(speakerSnap.tracks) ? speakerSnap.tracks : [];
      drawerBtn.textContent = `佇列 (${tracks.length})`;
      modeBtn.textContent = MODE_LABELS[speakerSnap.play_mode || "sequential"] || "順序";
      drawer.replaceChildren();
      drawer.appendChild(el("strong", null, `音箱播放佇列（${activeDevid || "未選裝置"} · ${speakerSnap.play_state || "stopped"}）`));
      if (!tracks.length) {
        drawer.appendChild(el("p", "muted", "音箱佇列目前為空。"));
        return;
      }
      for (const tr of tracks) {
        const row = el("div", "cred-item");
        row.appendChild(el("span", null, `${tr.is_current ? "▶ " : `${tr.index + 1}. `}${tr.title}`));
        const acts = el("div", "actions");
        const jumpBtn = Object.assign(el("button", "btn btn-sm", "播放"), { type: "button", disabled: Boolean(tr.is_current) });
        jumpBtn.addEventListener("click", () => speakerAction("jump", { index: tr.index }));
        const remBtn = Object.assign(el("button", "btn btn-sm btn-danger", "移除"), { type: "button" });
        remBtn.addEventListener("click", () => speakerAction("queue", { action: "remove", index: tr.index }));
        acts.appendChild(jumpBtn);
        acts.appendChild(remBtn);
        row.appendChild(acts);
        drawer.appendChild(row);
      }
    }

    async function speakerAction(action, body) {
      const devid = resolvePreferredDevid();
      if (!devid) return;
      try {
        const res = await callApi(`/api/portal/devices/${encodeURIComponent(devid)}/playback/${action}`, {
          method: "POST", body: JSON.stringify(body || {}),
        });
        if (res && res.playback) {
          speakerSnap = res.playback;
          renderDrawer();
        }
      } catch (err) {
        const statusEl = document.getElementById("media-status") || document.getElementById("settings-status");
        if (statusEl && typeof setBanner === "function") setBanner(statusEl, err.message || "音箱佇列操作失敗", true);
      }
    }

    function playBrowserTrack(track, queueList = null, index = 0) {
      if (!track || !track.video_id) return;
      currentTrack = track;
      if (Array.isArray(queueList) && queueList.length) {
        browserQueue = queueList;
        browserIndex = Math.max(0, Math.min(index, queueList.length - 1));
      } else {
        browserQueue = [track];
        browserIndex = 0;
      }
      showBar();
      titleEl.textContent = track.title || track.video_id;
      subEl.textContent = track.author ? ` · ${track.author}` : "";
      audioEl.src = `/api/portal/media/preview/${encodeURIComponent(track.video_id)}.m4a`;
      if (typeof audioEl.play === "function") audioEl.play().catch(() => {});
    }

    function stepBrowser(delta) {
      if (browserQueue.length && browserIndex >= 0) {
        const nxt = browserIndex + delta;
        if (nxt >= 0 && nxt < browserQueue.length) {
          playBrowserTrack(browserQueue[nxt], browserQueue, nxt);
          return;
        }
      }
      speakerAction(delta > 0 ? "next" : "prev", {});
    }

    audioEl.addEventListener("ended", () => {
      if (browserQueue.length && browserIndex + 1 < browserQueue.length) stepBrowser(+1);
    });
    prevBtn.addEventListener("click", () => stepBrowser(-1));
    nextBtn.addEventListener("click", () => stepBrowser(+1));
    modeBtn.addEventListener("click", () => {
      const cur = speakerSnap.play_mode || "sequential";
      const nxt = MODE_ORDER[(MODE_ORDER.indexOf(cur) + 1) % MODE_ORDER.length];
      return speakerAction("mode", { play_mode: nxt });
    });
    castBtn.addEventListener("click", () => runBusy(castBtn, "投放中…", async () => {
      const devid = resolvePreferredDevid();
      if (!devid || !currentTrack) return;
      await speakerAction("play", { tracks: browserQueue.length ? browserQueue : [currentTrack], index: Math.max(0, browserIndex) });
    }));
    drawerBtn.addEventListener("click", () => drawer.classList.toggle("hidden"));
    hideBtn.addEventListener("click", () => { host.classList.add("hidden"); host.hidden = true; });

    function bindDevice(devid) {
      activeDevid = devid || "";
      if (evtSrc && typeof evtSrc.close === "function") evtSrc.close();
      evtSrc = null;
      if (!activeDevid) return;
      if (typeof globalThis.EventSource === "function") {
        try {
          evtSrc = new globalThis.EventSource(`/api/portal/devices/${encodeURIComponent(activeDevid)}/playback/events`);
          evtSrc.addEventListener("snapshot", (ev) => {
            try {
              const p = JSON.parse(ev.data || "{}");
              if (p.playback) {
                speakerSnap = p.playback;
                if (!currentTrack && p.playback.current_track) {
                  currentTrack = p.playback.current_track;
                  titleEl.textContent = currentTrack.title || "";
                  showBar();
                }
                renderDrawer();
              }
            } catch { /* ignore */ }
          });
        } catch { /* ignore */ }
      }
      callApi(`/api/portal/devices/${encodeURIComponent(activeDevid)}/playback`).then((res) => {
        if (res && res.playback) { speakerSnap = res.playback; renderDrawer(); }
      }).catch(() => {});
    }

    const initialDev = resolvePreferredDevid();
    if (initialDev) bindDevice(initialDev);
    else {
      callApi("/api/portal/devices").then((res) => {
        const first = (res && Array.isArray(res.devices) && res.devices[0] && res.devices[0].devid) || "";
        if (first) bindDevice(first);
      }).catch(() => {});
    }

    const api = { playBrowserTrack, bindDevice, getCurrentTrack: () => currentTrack };
    globalThis.BaoStickyPlayer = api;
    return api;
  };
})();
