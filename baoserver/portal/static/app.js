/* Slim Portal page bootstrapper, flat sidebar active state & Sticky Mini-Player mount (A63). */
function getCsrfToken() {
  return globalThis.BaoPortalCommon.getCsrfToken();
}

function setBanner(el, msg, isError = false) {
  return globalThis.BaoPortalCommon.setBanner(el, msg, isError);
}

async function apiJson(url, options = {}) {
  return globalThis.BaoPortalCommon.apiJson(url, options);
}

function confirmModal(title, message) {
  return globalThis.BaoPortalCommon.confirmModal(title, message);
}

function withButtonBusy(btn, busyText, fn) {
  return globalThis.BaoPortalCommon.withButtonBusy(btn, busyText, fn);
}

function surfaceImportError(statusIds, scriptLabel, err) {
  const msg = `載入頁面腳本失敗（${scriptLabel}）：${(err && err.message) || String(err || "未知錯誤")}`;
  for (const id of statusIds) {
    const el = document.getElementById(id);
    if (el) {
      if (globalThis.BaoPortalCommon && typeof globalThis.BaoPortalCommon.setBanner === "function") {
        globalThis.BaoPortalCommon.setBanner(el, msg, true);
      } else {
        el.textContent = msg;
        el.className = "status-banner err";
      }
      return;
    }
  }
  const container = document.querySelector("main.container") || document.body;
  if (container && typeof document.createElement === "function") {
    const banner = document.createElement("div");
    banner.className = "status-banner err";
    banner.textContent = msg;
    if (typeof container.prepend === "function") container.prepend(banner);
    else container.appendChild(banner);
  }
}

function mountPageScript(scriptUrl, initGlobalName, statusIds, label) {
  import(scriptUrl)
    .then(() => {
      const fn = globalThis[initGlobalName];
      if (typeof fn === "function") {
        const portalCommon = globalThis.BaoPortalCommon;
        fn({
          apiJson,
          setBanner,
          confirmModal,
          withButtonBusy,
          formatMqttError: portalCommon && portalCommon.formatMqttError,
        });
      } else {
        surfaceImportError(statusIds, label, new Error(`${initGlobalName} unavailable`));
      }
    })
    .catch((err) => surfaceImportError(statusIds, label, err));
}

function syncFlatSidebarActive(page) {
  if (typeof globalThis.syncSidebarActive === "function") {
    globalThis.syncSidebarActive(page);
    return;
  }
  const targetKey = page || "";
  document.querySelectorAll(".sidebar-nav .nav-leaf").forEach((link) => {
    const isMatch = link.getAttribute("data-nav-key") === targetKey;
    link.classList.toggle("active", isMatch);
  });
}

async function mountGlobalDockIfPresent() {
  if (!document.getElementById("global-playback-dock")) return;
  try {
    await import("/portal/static/global_playback_dock.js?v=33");
    if (typeof globalThis.initGlobalPlaybackDock === "function") {
      const common = globalThis.BaoPortalCommon || {};
      globalThis.initGlobalPlaybackDock({
        apiJson,
        setBanner,
        withButtonBusy,
        formatMqttError: common.formatMqttError,
      });
    }
  } catch (err) {
    surfaceImportError(["alarms-status", "media-status", "settings-status", "admin-status", "info-status", "dashboard-status"], "global_playback_dock.js", err);
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  try {
    await Promise.all([
      import("/portal/static/portal_common.js?v=33"),
      import("/portal/static/sidebar_nav.js?v=33").catch(() => {}),
    ]);
  } catch (err) {
    surfaceImportError(["alarms-status", "settings-status", "admin-status", "info-status", "media-status", "dashboard-status"], "portal_common.js", err);
    return;
  }
  const common = globalThis.BaoPortalCommon;
  common.bindLogout();
  const page = document.body.getAttribute("data-page") || "";
  if (typeof globalThis.initCollapsibleSidebar === "function") {
    globalThis.initCollapsibleSidebar({ page });
  } else {
    syncFlatSidebarActive(page);
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("hashchange", () => syncFlatSidebarActive(page));
    }
  }

  mountGlobalDockIfPresent();

  const pageScripts = {
    dashboard: ["/portal/static/dashboard.js?v=33", "initDashboardPage", ["dashboard-status"], "dashboard.js"],
    alarms: ["/portal/static/alarms_ctrl.js?v=33", "initAlarmsPage", ["alarms-status", "box-controls-status"], "alarms_ctrl.js"],
    settings: ["/portal/static/settings_ctrl.js?v=33", "initSettingsPage", ["settings-status", "byok-status"], "settings_ctrl.js"],
    admin: ["/portal/static/admin_ctrl.js?v=33", "initAdminPage", ["admin-status", "users-status", "ytlite-status"], "admin_ctrl.js"],
    info: ["/portal/static/info_ctrl.js?v=33", "initInfoPage", ["info-status"], "info_ctrl.js"],
  };
  if (page === "login") common.initLoginPage();
  else if (page === "register") common.initRegisterPage();
  else if (page === "history") common.initHistoryPage();
  else if (page === "media") {
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("hashchange", () => {
        if (typeof globalThis.syncMediaHashSection === "function") globalThis.syncMediaHashSection();
      });
    }
    Promise.all([
      import("/portal/static/media_channels.js?v=33"),
      import("/portal/static/media_topics.js?v=33"),
      import("/portal/static/ytlite_curation.js?v=33").catch(() => {}),
      import("/portal/static/playback_studio.js?v=33"),
    ])
      .then(() => mountPageScript("/portal/static/media_prefs.js?v=33", "initMediaPage", ["media-status", "mc-inline-status"], "media_prefs.js"))
      .catch((err) => surfaceImportError(["media-status", "mc-inline-status"], "media modules", err));
  } else if (pageScripts[page]) {
    mountPageScript(...pageScripts[page]);
  }
});
