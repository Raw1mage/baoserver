/* Controller for /portal/remote: box controls, playback deck, alarms, timers & DND save bar. */
(function () {
  function initRemotePage(deps) {
    const common = globalThis.BaoPortalCommon || {};
    const apiJson = (deps && deps.apiJson) || common.apiJson;
    const setBanner = (deps && deps.setBanner) || common.setBanner;
    const withButtonBusy = (deps && deps.withButtonBusy) || common.withButtonBusy;
    const formatMqttError = (deps && deps.formatMqttError) || common.formatMqttError;

    const form = document.getElementById("settings-form");
    const selectEl = document.getElementById("device-select");
    const statusEl = document.getElementById("remote-status");
    let boxControlsCtrl = null;
    let dirtyCtrl = null;

    function setVisible(node, visible) {
      if (!node) return;
      node.hidden = !visible;
      if (visible && node.classList) node.classList.remove("hidden");
      else if (node.classList) node.classList.add("hidden");
    }

    async function loadDeviceRemote(devid) {
      if (!devid) return;
      if (statusEl) setBanner(statusEl, "");
      try {
        const data = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`);
        const s = (data && data.settings) || {};
        if (dirtyCtrl) {
          dirtyCtrl.applySettingsToDom(s);
          dirtyCtrl.captureBaseline();
        }
        if (boxControlsCtrl) await boxControlsCtrl.loadForDevice(devid);
      } catch (err) {
        if (statusEl) setBanner(statusEl, (err && err.message) || "載入音箱遙控資料失敗", true);
      }
    }

    async function boot() {
      try {
        await Promise.all([
          import("/portal/static/box_alarms_nag_ui.js?v=32"),
          import("/portal/static/box_alarms.js?v=32"),
          import("/portal/static/box_timers.js?v=32"),
          import("/portal/static/box_playback_deck.js?v=32"),
          import("/portal/static/box_controls.js?v=32"),
          import("/portal/static/settings_dirty.js?v=32"),
        ]);
      } catch (err) {
        if (statusEl) setBanner(statusEl, `載入遙控模組失敗：${(err && err.message) || String(err || "未知錯誤")}`, true);
        return;
      }
      if (typeof globalThis.createSettingsDirtyController === "function" && form) {
        dirtyCtrl = globalThis.createSettingsDirtyController({
          form,
          actionsEl: document.getElementById("box-settings-actions"),
          hintEl: document.getElementById("settings-dirty-hint"),
          cancelBtn: document.getElementById("box-settings-cancel-btn"),
          saveBtn: document.getElementById("box-settings-save-btn"),
          statusEl,
          selectEl,
          setVisible,
          setBanner,
        });
      }
      if (typeof globalThis.initBoxControls === "function") {
        boxControlsCtrl = globalThis.initBoxControls({
          apiJson,
          setBanner,
          withButtonBusy,
          formatMqttError,
        });
      }
      if (selectEl && selectEl.value) await loadDeviceRemote(selectEl.value);
    }

    if (selectEl) {
      selectEl.addEventListener("change", () => loadDeviceRemote(selectEl.value));
    }

    if (form && selectEl) {
      const saveBtn = document.getElementById("box-settings-save-btn") || form.querySelector('button[type="submit"]');
      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const devid = selectEl.value;
        if (!devid || !dirtyCtrl) return;
        if (statusEl) setBanner(statusEl, "");
        const payload = dirtyCtrl.readFormPayload();
        const run = typeof withButtonBusy === "function" ? withButtonBusy : (_b, _t, fn) => fn();
        await run(saveBtn, "儲存中…", async () => {
          try {
            const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`, {
              method: "PATCH",
              body: JSON.stringify(payload),
            });
            let msg = "勿擾時段設定已儲存。";
            if (res && res.mqtt_push) {
              msg += res.mqtt_push.pushed ? "已即時同步推播至音箱。" : "（音箱目前 MQTT 離線，將於上線後同步。）";
            }
            if (statusEl) setBanner(statusEl, msg);
            dirtyCtrl.captureBaseline();
          } catch (err) {
            if (statusEl) setBanner(statusEl, (err && err.message) || "儲存勿擾時段失敗", true);
          }
        });
      });
    }

    boot();
  }

  globalThis.initRemotePage = initRemotePage;
})();
