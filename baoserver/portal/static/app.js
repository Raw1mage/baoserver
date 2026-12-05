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
  const hash = (typeof window !== "undefined" && window.location && window.location.hash) || "";
  const search = (typeof window !== "undefined" && window.location && window.location.search) || "";
  let targetKey = page;
  if (page === "settings" && (search.includes("section=ai") || hash === "#byok-card" || hash === "#panel-llm")) targetKey = "settings_ai";
  else if (page === "media") {
    if (hash === "#discover" || search.includes("section=discover")) targetKey = "media_discover";
    else if (hash === "#play-history" || search.includes("section=play-history")) targetKey = "media_history";
    else if (hash === "#prefs" || search.includes("section=prefs")) targetKey = "media_prefs";
  }
  document.querySelectorAll(".sidebar-nav .nav-leaf").forEach((link) => {
    const isMatch = link.getAttribute("data-nav-key") === targetKey;
    link.classList.toggle("active", isMatch);
  });
}

async function mountStickyPlayerIfPresent() {
  if (!document.getElementById("playback-mini-player")) return;
  try {
    await import("/portal/static/playback_player.js?v=26");
    if (typeof globalThis.initStickyPlayer === "function") {
      globalThis.initStickyPlayer({ apiJson, setBanner, withButtonBusy });
    }
  } catch (err) {
    surfaceImportError(["media-status", "settings-status", "dashboard-status"], "playback_player.js", err);
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  try {
    await Promise.all([
      import("/portal/static/portal_common.js?v=26"),
      import("/portal/static/sidebar_nav.js?v=26").catch(() => {}),
    ]);
  } catch (err) {
    surfaceImportError(["settings-status", "media-status", "users-status", "ytlite-status", "dashboard-status", "agents-status"], "portal_common.js", err);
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

  mountStickyPlayerIfPresent();

  const pageScripts = {
    dashboard: ["/portal/static/dashboard.js?v=26", "initDashboardPage", ["dashboard-status"], "dashboard.js"],
    settings: ["/portal/static/settings_ctrl.js?v=26", "initSettingsPage", ["settings-status", "byok-status"], "settings_ctrl.js"],
    agents: ["/portal/static/agents.js?v=26", "initAgentsPage", ["agents-status"], "agents.js"],
    users: ["/portal/static/users.js?v=26", "initUsersPage", ["users-status"], "users.js"],
  };
  if (page === "login") common.initLoginPage();
  else if (page === "register") common.initRegisterPage();
  else if (page === "history") common.initHistoryPage();
  else if (page === "ytlite") {
    import("/portal/static/ytlite_curation.js?v=26").catch(() => {})
      .then(() => mountPageScript("/portal/static/ytlite.js?v=26", "initYtlitePage", ["ytlite-status"], "ytlite.js"));
  } else if (page === "media") {
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("hashchange", () => {
        if (typeof globalThis.syncMediaHashSection === "function") globalThis.syncMediaHashSection();
      });
    }
    Promise.all([
      import("/portal/static/media_channels.js?v=26"),
      import("/portal/static/media_topics.js?v=26"),
      import("/portal/static/ytlite_curation.js?v=26").catch(() => {}),
      import("/portal/static/playback_studio.js?v=26"),
    ])
      .then(() => mountPageScript("/portal/static/media_prefs.js?v=26", "initMediaPage", ["media-status", "mc-inline-status"], "media_prefs.js"))
      .catch((err) => surfaceImportError(["media-status", "mc-inline-status"], "media modules", err));
  } else if (pageScripts[page]) {
    mountPageScript(...pageScripts[page]);
  }
});
