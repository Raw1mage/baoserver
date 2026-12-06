/* Owner-only controller for /portal/admin: 2-tab switch (#users / #ytlite) reusing users.js & ytlite.js. */
(function () {
  const setVis = (n, on) => { if (n) { n.hidden = !on; if (n.classList) n.classList.toggle("hidden", !on); } };

  function initAdminPage(deps) {
    const common = globalThis.BaoPortalCommon || {};
    const ctxDeps = { apiJson: (deps && deps.apiJson) || common.apiJson, setBanner: (deps && deps.setBanner) || common.setBanner, confirmModal: (deps && deps.confirmModal) || common.confirmModal, withButtonBusy: (deps && deps.withButtonBusy) || common.withButtonBusy };
    const statusEl = document.getElementById("admin-status"), usersWrap = document.getElementById("users"), ytliteWrap = document.getElementById("config");
    let usersMounted = false, ytliteMounted = false;

    async function mountPanel(sec) {
      if (sec === "users" && !usersMounted) {
        usersMounted = true;
        try { await import("/portal/static/users.js?v=33"); if (typeof globalThis.initUsersPage === "function") globalThis.initUsersPage(ctxDeps); }
        catch (err) { usersMounted = false; if (statusEl) ctxDeps.setBanner(statusEl, `載入成員模組失敗：${(err && err.message) || "未知錯誤"}`, true); }
      } else if (sec === "ytlite" && !ytliteMounted) {
        ytliteMounted = true;
        try { await import("/portal/static/ytlite.js?v=33"); if (typeof globalThis.initYtlitePage === "function") globalThis.initYtlitePage(ctxDeps); }
        catch (err) { ytliteMounted = false; if (statusEl) ctxDeps.setBanner(statusEl, `載入媒體引擎模組失敗：${(err && err.message) || "未知錯誤"}`, true); }
      }
    }

    function applyAdminTab(sec, pushUrl = false) {
      const clean = sec === "ytlite" ? "ytlite" : "users";
      setVis(usersWrap, clean === "users"); setVis(ytliteWrap, clean === "ytlite");
      if (typeof document.querySelectorAll === "function") {
        document.querySelectorAll("#admin-tabs .portal-tab-btn").forEach((b) => {
          const act = b.getAttribute("data-admin-tab") === clean;
          b.setAttribute("aria-selected", String(act)); b.setAttribute("tabindex", act ? "0" : "-1");
        });
      }
      if (pushUrl && typeof window !== "undefined" && window.history && typeof window.history.replaceState === "function") window.history.replaceState(null, "", `/portal/admin#${clean}`);
      mountPanel(clean);
      if (typeof window !== "undefined" && typeof window.scrollTo === "function") {
        window.scrollTo(0, 0); if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => window.scrollTo(0, 0));
      }
    }

    function syncFromUrl() {
      const h = (typeof window !== "undefined" && window.location && window.location.hash) || "";
      const s = (typeof window !== "undefined" && window.location && window.location.search) || "";
      applyAdminTab((h === "#ytlite" || h === "#config" || s.includes("section=ytlite")) ? "ytlite" : "users", false);
    }

    if (typeof document.querySelectorAll === "function") {
      const tabs = Array.from(document.querySelectorAll("#admin-tabs .portal-tab-btn") || []);
      tabs.forEach((b, idx) => {
        b.addEventListener("click", () => applyAdminTab(b.getAttribute("data-admin-tab") || "users", true));
        b.addEventListener("keydown", (ev) => {
          const nxt = ev.key === "ArrowRight" ? (idx + 1) % tabs.length : ev.key === "ArrowLeft" ? (idx - 1 + tabs.length) % tabs.length : -1;
          if (nxt >= 0) { ev.preventDefault(); tabs[nxt].click(); if (typeof tabs[nxt].focus === "function") tabs[nxt].focus(); }
        });
      });
    }
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") window.addEventListener("hashchange", syncFromUrl);
    syncFromUrl();
  }

  globalThis.initAdminPage = initAdminPage;
})();
