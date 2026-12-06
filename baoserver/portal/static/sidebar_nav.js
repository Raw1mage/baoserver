/* CMSAI-aligned collapsible full-screen sidebar, drawer/pin layout & route active sync (DD-7). */
(function () {
  const STORAGE_KEY = "baoserver.portal.sidebar.v1";
  const DESKTOP_MIN_PX = 768;

  function isDesktop() {
    if (typeof window === "undefined") return false;
    return Number(window.innerWidth || 0) >= DESKTOP_MIN_PX;
  }

  function loadPinnedPref() {
    try {
      if (typeof window === "undefined" || !window.localStorage) return false;
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (!raw) return false;
      const parsed = JSON.parse(raw);
      return Boolean(parsed && parsed.pinned === true);
    } catch (_) {
      return false;
    }
  }

  function savePinnedPref(pinned) {
    try {
      if (typeof window !== "undefined" && window.localStorage) {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ pinned: Boolean(pinned) }));
      }
    } catch (_) {
      /* ignore storage errors in restricted contexts */
    }
  }

  function hasOpenSelectInside(container) {
    if (!container || typeof document === "undefined") return false;
    const activeEl = document.activeElement;
    if (activeEl && container.contains(activeEl) && String(activeEl.tagName || "").toUpperCase() === "SELECT") {
      if (typeof activeEl.blur === "function") activeEl.blur();
      return true;
    }
    return Boolean(typeof container.querySelector === "function" && container.querySelector("[aria-expanded='true'].dropdown-toggle"));
  }

  function computeActiveNavKey(page) {
    if (typeof window === "undefined" || !window.location) return page || "";
    const path = String(window.location.pathname || "");
    if (path === "/portal" || path === "/portal/") return "dashboard";
    if (path.startsWith("/portal/alarms") || path.startsWith("/portal/remote")) return "alarms";
    if (path.startsWith("/portal/media")) return "media";
    if (path.startsWith("/portal/history")) return "history";
    if (path.startsWith("/portal/settings") || path.startsWith("/portal/agents")) return "settings";
    if (path.startsWith("/portal/admin") || path.startsWith("/portal/users") || path.startsWith("/portal/ytlite")) return "admin";
    if (path.startsWith("/portal/info")) return "info";
    return page || "";
  }

  function syncSidebarActive(page) {
    const targetKey = computeActiveNavKey(page);
    document.querySelectorAll(".sidebar-nav .nav-leaf").forEach((link) => {
      const match = link.getAttribute("data-nav-key") === targetKey;
      link.classList.toggle("active", match);
    });
    if (typeof document.querySelectorAll === "function") {
      document.querySelectorAll("details.nav-audience-group").forEach((grp) => {
        if (!grp || typeof grp.querySelectorAll !== "function") return;
        const leaves = Array.from(grp.querySelectorAll(".nav-leaf") || []);
        const hasActive = leaves.some((l) => l.getAttribute("data-nav-key") === targetKey);
        if (hasActive) grp.open = true;
      });
    }
    const brand = document.querySelector(".portal-topbar .brand");
    if (brand) brand.classList.toggle("active", targetKey === "dashboard");
  }

  function bindThemeAndFontPrefs(sidebar) {
    const tApi = globalThis.BaoPortalTheme || null;
    const clampPx = (v) => (tApi && typeof tApi.clampFontPx === "function" ? tApi.clampFontPx(v) : Math.max(12, Math.min(24, Number.parseInt(String(v || 16), 10) || 16)));
    const readTheme = () => {
      if (tApi && typeof tApi.readThemePref === "function") return tApi.readThemePref();
      try { return (window.localStorage && window.localStorage.getItem("bao_theme")) || "auto"; } catch (_) { return "auto"; }
    };
    const readPx = () => {
      if (tApi && typeof tApi.readFontPx === "function") return tApi.readFontPx();
      try { return clampPx(window.localStorage && window.localStorage.getItem("bao_font_px")); } catch (_) { return 16; }
    };
    const setTheme = (pref) => {
      if (tApi && typeof tApi.applyThemePref === "function") tApi.applyThemePref(pref, true);
      else if (document.documentElement && document.documentElement.dataset) {
        document.documentElement.dataset.themePref = pref;
        if (pref !== "auto") document.documentElement.dataset.theme = pref;
        try { if (window.localStorage) window.localStorage.setItem("bao_theme", pref); } catch (_) {}
      }
      const cur = readTheme();
      sidebar.querySelectorAll(".theme-opt-btn").forEach((b) => b.setAttribute("aria-pressed", String(b.getAttribute("data-theme-pref") === cur)));
    };
    const setPx = (next) => {
      const px = tApi && typeof tApi.applyFontPx === "function" ? tApi.applyFontPx(next, true) : clampPx(next);
      if (!tApi) {
        if (document.documentElement && document.documentElement.dataset) document.documentElement.dataset.fontPx = String(px);
        try { if (window.localStorage) window.localStorage.setItem("bao_font_px", String(px)); } catch (_) {}
      }
      const rd = document.getElementById("font-px-readout");
      if (rd) rd.textContent = `${px}px`;
    };
    sidebar.querySelectorAll(".theme-opt-btn").forEach((b) => {
      b.addEventListener("click", () => setTheme(b.getAttribute("data-theme-pref") || "auto"));
    });
    const dec = document.getElementById("font-dec-btn"), inc = document.getElementById("font-inc-btn");
    if (dec) dec.addEventListener("click", () => setPx(readPx() - 1));
    if (inc) inc.addEventListener("click", () => setPx(readPx() + 1));
    setTheme(readTheme());
    setPx(readPx());
  }

  function initCollapsibleSidebar(opts = {}) {
    const page = opts.page || (document.body ? document.body.getAttribute("data-page") || "" : "");
    const toggleBtn = document.getElementById("sidebar-toggle-btn");
    const pinBtn = document.getElementById("sidebar-pin-btn");
    const sidebar = document.getElementById("portal-sidebar");
    const backdrop = document.getElementById("portal-sidebar-backdrop");
    const mainRegion = document.getElementById("portal-main-region") || document.querySelector(".portal-main");

    syncSidebarActive(page);
    if (!sidebar || !toggleBtn) return { syncActive: () => syncSidebarActive(page) };
    bindThemeAndFontPrefs(sidebar);

    const persistedPinned = loadPinnedPref();
    const state = {
      pinned: persistedPinned,
      opened: Boolean(isDesktop() && persistedPinned),
    };

    function applyState() {
      const desktop = isDesktop();
      const effectivePin = Boolean(state.pinned && desktop);
      const isOpen = Boolean(state.opened);
      if (document.body && document.body.classList) {
        document.body.classList.toggle("sidebar-open", isOpen);
        document.body.classList.toggle("sidebar-pinned", Boolean(isOpen && effectivePin));
      }
      toggleBtn.setAttribute("aria-expanded", String(isOpen));
      sidebar.setAttribute("aria-hidden", String(!isOpen));
      if (pinBtn) {
        pinBtn.setAttribute("aria-pressed", String(Boolean(state.pinned)));
        const pinLbl = state.pinned ? "已固定側邊欄" : "固定側邊欄";
        const ic = globalThis.BaoPortalIcons;
        if (ic && typeof ic.setIconButton === "function") ic.setIconButton(pinBtn, "pin", pinLbl, 15);
        else pinBtn.textContent = pinLbl;
      }
      if (backdrop && backdrop.classList) {
        backdrop.classList.toggle("hidden", !isOpen || effectivePin);
        backdrop.setAttribute("aria-hidden", String(!isOpen || effectivePin));
      }
    }

    function closeIfUnpinned() {
      if (!state.opened) return;
      if (state.pinned && isDesktop()) return;
      state.opened = false;
      applyState();
    }

    toggleBtn.addEventListener("click", () => {
      state.opened = !state.opened;
      applyState();
    });

    if (pinBtn) {
      pinBtn.addEventListener("click", () => {
        if (!isDesktop()) return;
        state.pinned = !state.pinned;
        if (state.pinned) state.opened = true;
        savePinnedPref(state.pinned);
        applyState();
      });
    }

    if (backdrop) {
      backdrop.addEventListener("click", () => {
        if (hasOpenSelectInside(sidebar)) return;
        closeIfUnpinned();
      });
    }

    if (mainRegion) {
      mainRegion.addEventListener("click", () => closeIfUnpinned());
    }

    sidebar.querySelectorAll(".nav-leaf").forEach((link) => {
      link.addEventListener("click", () => {
        closeIfUnpinned();
        if (typeof setTimeout === "function") {
          setTimeout(() => syncSidebarActive(page), 0);
        }
      });
    });

    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("resize", () => {
        if (!isDesktop() && state.opened && state.pinned) {
          state.opened = false;
        } else if (isDesktop() && state.pinned && !state.opened) {
          state.opened = true;
        }
        applyState();
      });
      window.addEventListener("hashchange", () => syncSidebarActive(page));
    }

    applyState();
    return {
      syncActive: () => syncSidebarActive(page),
      getState: () => ({ opened: state.opened, pinned: state.pinned }),
      applyState,
    };
  }

  globalThis.initCollapsibleSidebar = initCollapsibleSidebar;
  globalThis.syncSidebarActive = syncSidebarActive;
})();
