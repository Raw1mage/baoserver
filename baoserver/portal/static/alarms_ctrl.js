/* Controller for /portal/alarms: box alarms, countdown timers & DND schedule (zero duplicate playback UI). */
(function () {
  function setVisible(node, visible) {
    if (!node) return;
    node.hidden = !visible;
    if (visible && node.classList) node.classList.remove("hidden");
    else if (node.classList) node.classList.add("hidden");
  }

  function initAlarmsPage(deps) {
    const common = globalThis.BaoPortalCommon || {};
    const apiJson = (deps && deps.apiJson) || common.apiJson;
    const setBanner = (deps && deps.setBanner) || common.setBanner;
    const confirmModal = (deps && deps.confirmModal) || common.confirmModal;
    const withButtonBusy = (deps && deps.withButtonBusy) || common.withButtonBusy;
    const formatMqttError = (deps && deps.formatMqttError) || common.formatMqttError;

    const form = document.getElementById("settings-form");
    const selectEl = document.getElementById("device-select");
    const statusEl = document.getElementById("alarms-status");
    const ctrlStatusEl = document.getElementById("box-controls-status");
    const alarmsPanel = document.getElementById("box-alarms-panel");
    const timersPanel = document.getElementById("box-timers-panel");
    const dndHint = document.getElementById("dnd-sync-hint");
    let alarmsCtrl = null, timersCtrl = null, dirtyCtrl = null, loadedDevid = "";

    const resolveActiveDevid = () => {
      const dock = globalThis.BaoGlobalDock || globalThis.BaoStickyPlayer;
      if (dock && typeof dock.getActiveDevid === "function") {
        const d = dock.getActiveDevid();
        if (d) return d;
      }
      const dockSel = document.getElementById("dock-dev-select");
      if (dockSel && dockSel.value) return dockSel.value;
      if (selectEl && selectEl.value) return selectEl.value;
      try {
        if (typeof window !== "undefined" && window.location && window.location.search) {
          return String(new URLSearchParams(window.location.search).get("devid") || "").trim();
        }
      } catch {}
      return "";
    };

    const formatPushNote = (res) => {
      const p = res && res.mqtt_push;
      if (!p) return "";
      if (p.pushed) return "（已同步至音箱）";
      return `（${String(p.message || "音箱離線，已存待同步")}）`;
    };

    async function loadDeviceAlarms(devid) {
      if (!devid) return;
      loadedDevid = devid;
      if (statusEl) setBanner(statusEl, "");
      if (alarmsCtrl) alarmsCtrl.setDevid(devid);
      if (timersCtrl) timersCtrl.setDevid(devid);
      try {
        const [setRes, aRes, tRes, mRes] = await Promise.all([
          apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`),
          apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/alarms`),
          apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/timers`),
          apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/mqtt/status`).catch(() => null),
        ]);
        if (dirtyCtrl && setRes) {
          dirtyCtrl.applySettingsToDom(setRes.settings || {});
          dirtyCtrl.captureBaseline();
        }
        if (alarmsCtrl && aRes) alarmsCtrl.renderAlarms(aRes.alarms || [], aRes.active_nags || []);
        if (timersCtrl && tRes) timersCtrl.renderTimers(tRes.timers || []);
        if (dndHint && mRes && mRes.mqtt) {
          dndHint.textContent = mRes.mqtt.online
            ? "音箱在線，儲存後將立即同步勿擾時段。"
            : "音箱離線，儲存後將於上線時同步。";
        }
      } catch (err) {
        if (statusEl) setBanner(statusEl, (err && err.message) || "載入鬧鐘與排程失敗", true);
      }
    }

    const modUrl = (n) => (common && typeof common.assetUrl === "function" ? common.assetUrl(n) : `/portal/static/${n}`);
    const loadAsset = (n) => { const u = modUrl(n); return import(u); };
    async function boot() {
      try {
        await Promise.all([
          loadAsset("box_alarms_nag_ui.js"),
          loadAsset("box_alarms.js"),
          loadAsset("box_timers.js"),
          loadAsset("settings_dirty.js"),
        ]);
      } catch (err) {
        if (statusEl) setBanner(statusEl, `載入鬧鐘模組失敗：${(err && err.message) || "未知錯誤"}`, true);
        return;
      }
      const runBusy = typeof withButtonBusy === "function" ? withButtonBusy : (_b, _l, fn) => fn();
      const mapMqttErr = (e, fb) => (typeof formatMqttError === "function" ? formatMqttError(e, { context: "control", fallback: fb }) : (e && e.message) || fb);
      if (typeof globalThis.createSettingsDirtyController === "function" && form) {
        dirtyCtrl = globalThis.createSettingsDirtyController({
          form, actionsEl: document.getElementById("box-settings-actions"), hintEl: document.getElementById("settings-dirty-hint"),
          cancelBtn: document.getElementById("box-settings-cancel-btn"), saveBtn: document.getElementById("box-settings-save-btn"),
          statusEl, selectEl: selectEl || document.getElementById("dock-dev-select"), setVisible, setBanner,
        });
      }
      if (typeof globalThis.initBoxAlarms === "function" && alarmsPanel) {
        alarmsCtrl = globalThis.initBoxAlarms({ alarmsPanel, statusEl: ctrlStatusEl || statusEl, apiJson, setBanner, confirmModal, runBusy, mapMqttErr, formatPushNote, onReload: loadDeviceAlarms });
      }
      if (typeof globalThis.initBoxTimers === "function" && timersPanel) {
        timersCtrl = globalThis.initBoxTimers({ timersPanel, statusEl: ctrlStatusEl || statusEl, apiJson, setBanner, onReload: loadDeviceAlarms });
      }
      const initDev = resolveActiveDevid();
      if (initDev) await loadDeviceAlarms(initDev);
    }

    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("bao:device-changed", (ev) => {
        const d = (ev && ev.detail && ev.detail.devid) || resolveActiveDevid();
        if (d && d !== loadedDevid) loadDeviceAlarms(d);
      });
    }

    if (selectEl) {
      selectEl.addEventListener("change", () => {
        if (globalThis.BaoGlobalDock && typeof globalThis.BaoGlobalDock.bindDevice === "function") {
          globalThis.BaoGlobalDock.bindDevice(selectEl.value);
        }
        loadDeviceAlarms(selectEl.value);
      });
    }

    if (form) {
      const saveBtn = document.getElementById("box-settings-save-btn") || form.querySelector('button[type="submit"]');
      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const devid = resolveActiveDevid();
        if (!devid || !dirtyCtrl) return;
        if (statusEl) setBanner(statusEl, "");
        const run = typeof withButtonBusy === "function" ? withButtonBusy : (_b, _t, fn) => fn();
        await run(saveBtn, "儲存中…", async () => {
          try {
            const res = await apiJson(`/api/portal/devices/${encodeURIComponent(devid)}/settings`, { method: "PATCH", body: JSON.stringify(dirtyCtrl.readFormPayload()) });
            let msg = "勿擾時段設定已儲存。";
            if (res && res.mqtt_push) msg += res.mqtt_push.pushed ? "已即時同步推播至音箱。" : "（音箱目前 MQTT 離線，將於上線後同步。）";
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

  globalThis.initAlarmsPage = initAlarmsPage;
})();
