/* Slim Portal page bootstrapper, flat sidebar active state & Sticky Mini-Player mount (A63). */
function assetUrl(name) {
  const common = globalThis.BaoPortalCommon;
  if (common && typeof common.assetUrl === "function") return common.assetUrl(name);
  const clean = String(name || "").replace(/^\/portal\/static\//, "").split("?")[0];
  if (typeof document === "undefined" || typeof document.querySelector !== "function") return `/portal/static/${clean}`;
  const meta = document.querySelector('meta[name="portal-asset-manifest"]');
  const raw = meta && typeof meta.getAttribute === "function" ? meta.getAttribute("content") : "";
  if (raw) {
    try {
      const m = JSON.parse(raw);
      if (m && m[clean]) return `/portal/static/${clean}?v=${encodeURIComponent(String(m[clean]))}`;
    } catch { /* ignore invalid manifest */ }
  }
  return `/portal/static/${clean}`;
}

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
    const dockUrl = assetUrl("global_playback_dock.js");
    await import(dockUrl);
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
    const commonUrl = assetUrl("portal_common.js");
    const iconsUrl = assetUrl("portal_icons.js");
    const toastUrl = assetUrl("portal_toast.js");
    const sidebarUrl = assetUrl("sidebar_nav.js");
    await Promise.all([
      import(commonUrl),
      import(iconsUrl).catch(() => {}),
      import(toastUrl).catch(() => {}),
      import(sidebarUrl).catch(() => {}),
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
    dashboard: [assetUrl("dashboard.js"), "initDashboardPage", ["dashboard-status"], "dashboard.js"],
    alarms: [assetUrl("alarms_ctrl.js"), "initAlarmsPage", ["alarms-status", "box-controls-status"], "alarms_ctrl.js"],
    settings: [assetUrl("settings_ctrl.js"), "initSettingsPage", ["settings-status", "byok-status"], "settings_ctrl.js"],
    admin: [assetUrl("admin_ctrl.js"), "initAdminPage", ["admin-status", "users-status", "ytlite-status"], "admin_ctrl.js"],
    info: [assetUrl("info_ctrl.js"), "initInfoPage", ["info-status"], "info_ctrl.js"],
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
    const chUrl = assetUrl("media_channels.js");
    const tpUrl = assetUrl("media_topics.js");
    const curPrevUrl = assetUrl("ytlite_curation_preview.js");
    const curUrl = assetUrl("ytlite_curation.js");
    const psUrl = assetUrl("playback_studio.js");
    Promise.all([
      import(chUrl),
      import(tpUrl),
      import(curPrevUrl).catch(() => {}).then(() => import(curUrl).catch(() => {})),
      import(psUrl),
    ])
      .then(() => mountPageScript(assetUrl("media_prefs.js"), "initMediaPage", ["media-status", "mc-inline-status"], "media_prefs.js"))
      .catch((err) => surfaceImportError(["media-status", "mc-inline-status"], "media modules", err));
  } else if (pageScripts[page]) {
    mountPageScript(...pageScripts[page]);
  }
});
